# -*- coding: utf-8 -*-
"""冰魄魄 GUI（bingpopo-gui）的离线 UI 回归与提速测试（offscreen，隔离数据目录）。"""
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TEST_DATA = tempfile.mkdtemp(prefix='bingpopo_gui_tests_')
_OLD_ENV = {k: os.environ.get(k) for k in
            ('LOCALAPPDATA', 'BINGPOPO_GUI_DATA_DIR', 'QT_QPA_PLATFORM',
             'BINGPO_DIAG_DIR')}
os.environ['LOCALAPPDATA'] = TEST_DATA
os.environ['BINGPOPO_GUI_DATA_DIR'] = os.path.join(TEST_DATA, 'bingpopo-gui')
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['BINGPO_DIAG_DIR'] = os.path.join(TEST_DATA, 'diag')
if os.name == 'nt':
    dll_dir = os.path.join(sys.prefix, 'Lib', 'site-packages', 'pywin32_system32')
    if os.path.isdir(dll_dir):
        os.add_dll_directory(dll_dir)

from PySide6.QtWidgets import QApplication
from qfluentwidgets import setTheme, Theme, setThemeColor

from bingpopo_gui import app as app_module

# 还原环境变量，别影响其它测试模块对默认目录的假设
for _k, _v in _OLD_ENV.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v


class FluentUiRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication([])
        setTheme(Theme.DARK)
        setThemeColor('#58a6ff')
        cls.window = app_module.MainWindow()
        cls.window.timer.stop()
        cls.window.clip_timer.stop()

    @classmethod
    def tearDownClass(cls):
        cls.window.close()
        cls.qt_app.processEvents()
        shutil.rmtree(TEST_DATA, ignore_errors=True)

    def setUp(self):
        self.window.tasks = []
        self.window.dl_page.refresh(self.window.tasks)

    @staticmethod
    def task(task_id, filename, status='wait', size=1, progress=0.0):
        return {
            'id': task_id,
            'save_path': os.path.join(TEST_DATA, filename),
            'title': filename,
            'kind': 'video',
            'cover': '',
            'status': status,
            'size': size,
            'progress': progress,
            'speed': '',
            'qn': 16,
            'codec': 'avc',
        }

    def visible_ids(self, layout):
        result = []
        for i in range(layout.count()):
            widget = layout.itemAt(i).widget()
            if isinstance(widget, app_module.TaskRow):
                result.append(widget.task['id'])
        return result

    def test_navigation_fold_animation_keeps_scaled_items_intact(self):
        from PySide6.QtTest import QTest
        from qfluentwidgets import NavigationPushButton

        nav = self.window.navigationInterface
        panel = nav.panel
        self.window.show()
        self.qt_app.processEvents()
        buttons = [
            button for button in nav.findChildren(NavigationPushButton)
            if hasattr(button, 'text') and button.text().strip()
        ]
        panel.expand(useAni=False)
        expanded_width = panel.width()
        # 窗口刚显示时可能还有一次自动展开动画在跑；先停掉，否则 collapse()
        # 会因「动画进行中」直接 return（与测试顺序相关的偶发失败）
        if panel.expandAni.state() == panel.expandAni.State.Running:
            panel.expandAni.stop()
            panel.expand(useAni=False)
        panel.collapse()
        QTest.qWait(220)
        self.assertLessEqual(abs(panel.width() - 48), 1,
                             '紧凑导航宽度允许 Qt 1px 舍入误差')
        self.assertEqual([(button.width(), button.height()) for button in buttons],
                         [(40, 56)] * len(buttons))
        self.assertTrue(all(button.font().pixelSize() == 22 for button in buttons))
        panel.expand(useAni=False)
        self.assertEqual(panel.width(), expanded_width)
        self.assertTrue(all((button.width(), button.height()) == (310, 56)
                            for button in buttons))
        self.window.hide()

    def test_navigation_uses_balanced_scaled_fluent_metrics(self):
        from qfluentwidgets import NavigationPushButton, NavigationToolButton

        nav = self.window.navigationInterface
        self.assertEqual(nav.panel.expandWidth, 320)
        buttons = [
            button for button in nav.findChildren(NavigationPushButton)
            if hasattr(button, 'text') and button.text().strip()
        ]
        self.assertEqual([button.text() for button in buttons],
                         ['解析', '下载', '收藏', '设置', '关于'])
        for index, button in enumerate(buttons):
            with self.subTest(label=button.text()):
                self.assertEqual(button.objectName(), 'bvdNavItem%d' % index)
                self.assertEqual(button.font().pixelSize(), 22)
                self.assertEqual(button.property('bvdNavIconSize'), 28)
                self.assertEqual((button.width(), button.height()), (310, 56))
                self.assertEqual(button.indicatorRect().height(), 24)

        menu = nav.panel.menuButton
        self.assertIsInstance(menu, NavigationToolButton)
        self.assertFalse(menu.isHidden())
        self.assertEqual((menu.width(), menu.height()), (40, 36))

    def test_navigation_compact_expand_keeps_balanced_row_size(self):
        from qfluentwidgets import NavigationPushButton

        nav = self.window.navigationInterface
        buttons = [
            button for button in nav.findChildren(NavigationPushButton)
            if hasattr(button, 'text') and button.text().strip()
        ]
        nav.panel._setWidgetCompacted(True)
        self.assertTrue(all((button.width(), button.height()) == (40, 56)
                            for button in buttons))
        nav.panel._setWidgetCompacted(False)
        self.assertTrue(all((button.width(), button.height()) == (310, 56)
                            for button in buttons))

    def test_theme_change_rethemes_running_and_completed_rows(self):
        self.window.tasks = [
            self.task(3, 'running.mp4', status='running'),
            self.task(4, 'finished.mp4', status='done'),
        ]
        self.window.dl_page.refresh(self.window.tasks)
        with mock.patch.object(app_module.TaskRow, 'apply_theme') as apply_theme:
            self.window.on_theme_changed()
        self.assertEqual(apply_theme.call_count, 2)

    def test_parsed_video_shows_selection_list_and_updates_selected_count(self):
        page = self.window.parse_page
        page.on_parsed({
            'kind': 'video', 'title': '测试投稿', 'owner': '测试UP',
            'owner_mid': 123, 'bvid': 'BV1test123', 'duration': 24,
            'pubdate': 1700000000, 'cover': '',
            'pages': [{'cid': 456, 'title': 'P1', 'index': 1, 'duration': 24}],
        })
        self.assertIs(page.list_stack.currentWidget(), page.table)
        self.assertEqual(page.selection_label.text(), '已选 1 / 1')
        self.assertTrue(page.btn_add.isEnabled())
        page.table.item(0, 0).setCheckState(app_module.Qt.Unchecked)
        self.assertEqual(page.selection_label.text(), '已选 0 / 1')
        self.assertFalse(page.btn_now.isEnabled())

    def test_parse_quick_media_options_persist_as_task_defaults(self):
        page = self.window.parse_page
        page.ck_video.setChecked(False)
        page.ck_audio.setChecked(True)
        self.window.save_opt_defaults()
        self.assertFalse(self.window.settings['with_video'])
        self.assertTrue(self.window.settings['with_audio'])

    def test_settings_save_syncs_media_quick_toggles(self):
        settings = self.window.set_page
        settings.sw_video.setChecked(False)
        settings.sw_audio.setChecked(True)
        settings.save()
        self.assertFalse(self.window.parse_page.ck_video.isChecked())
        self.assertTrue(self.window.parse_page.ck_audio.isChecked())

    def test_parse_page_disables_download_actions_until_items_are_selected(self):
        page = self.window.parse_page
        self.assertFalse(page.btn_add.isEnabled())
        self.assertFalse(page.btn_now.isEnabled())

    def test_settings_sections_switch_without_scrolling_one_long_form(self):
        page = self.window.set_page
        self.assertEqual(page.section_keys, ('appearance', 'download', 'media', 'behavior'))
        for index, key in enumerate(page.section_keys):
            page.pivot.setCurrentItem(key)
            self.assertEqual(page.stack.currentIndex(), index)

    def test_login_success_closes_qr_dialog_on_ui_thread(self):
        from unittest import mock as _mock
        dialog = None
        with _mock.patch.object(app_module.threading, 'Thread') as thread:
            dialog = app_module.LoginDialog(self.window)
            thread.return_value.start.return_value = None
        try:
            dialog.show()
            self.qt_app.processEvents()
            emitted = []
            callback = lambda nav: emitted.append(nav)
            app_module.BUS.login.connect(callback)
            try:
                dialog._login_success_sig.emit({'uname': '测试账号', 'mid': 7})
                self.qt_app.processEvents()
            finally:
                app_module.BUS.login.disconnect(callback)
            self.assertEqual(emitted, [{'uname': '测试账号', 'mid': 7}])
            self.assertFalse(dialog.isVisible())
        finally:
            dialog.close()

    def test_subscribed_collection_load_auto_selects_first_collection(self):
        page = self.window.fav_page
        page.cat = 'collected'
        page.collected = []
        page.build_side()
        with mock.patch.object(page, 'select_side') as select_side:
            page.on_collected({'items': [
                {'id': 123456, 'title': '测试订阅合集', 'count': 12, 'up': '测试UP'}
            ]})
        self.assertEqual(page.side.count(), 1)
        select_side.assert_called_once_with(0)
        self.assertEqual(page.side_items[0]['id'], 123456)

    def test_stale_favorite_response_cannot_replace_current_folder(self):
        page = self.window.fav_page
        page.cat = 'fav'
        page.media_id = 4092218558
        page._fav_request_seq = 2
        page.items = []
        with mock.patch.object(page, 'render') as render:
            page.on_items({
                '_media_id': 48481758,
                '_request_seq': 1,
                'items': [{'bvid': 'BVold', 'title': '旧收藏夹内容'}],
                'total': 6540,
            }, 1)
        self.assertEqual(page.items, [])
        render.assert_not_called()

    def test_favorite_sidebar_text_is_visible_in_dark_theme(self):
        page = self.window.fav_page
        page.cat = 'fav'
        page.folders = [{'id': 1, 'title': '腐团', 'count': 1}]
        page.build_side()
        color = page.side.item(0).foreground().color()
        self.assertGreaterEqual(color.lightness(), 150)

    def test_favorite_request_captures_media_id_before_worker_starts(self):
        page = self.window.fav_page
        page.cat = 'fav'
        page.media_id = 4092218558
        page.search_edit.clear()
        page.order_box.setCurrentText('最新收藏')
        started = []
        with mock.patch.object(app_module.threading, 'Thread') as thread:
            thread.return_value.start.side_effect = lambda: started.append(
                thread.call_args.args[1] if thread.call_args.args else thread.call_args.kwargs)
            page.load_page(1)
        args = thread.call_args.kwargs.get('args')
        self.assertEqual(args[0], 4092218558)
        self.assertEqual(args[1], 'fav')
        self.assertEqual(args[2], 1)
        self.assertEqual(args[5], page._fav_request_seq)

    def test_queue_summary_counts_all_task_states(self):
        self.window.tasks = [
            self.task(10, 'running.mp4', status='running'),
            self.task(11, 'waiting.mp4', status='wait'),
            self.task(12, 'paused.mp4', status='pause'),
            self.task(13, 'failed.mp4', status='fail'),
            self.task(14, 'done.mp4', status='done'),
        ]
        self.window.dl_page.refresh(self.window.tasks)
        self.assertEqual(self.window.dl_page.metric_values['total'].text(), '5')
        self.assertEqual(self.window.dl_page.metric_values['running'].text(), '1')
        self.assertEqual(self.window.dl_page.metric_values['waiting'].text(), '2')
        self.assertEqual(self.window.dl_page.metric_values['failed'].text(), '1')
        self.assertEqual(self.window.dl_page.metric_values['done'].text(), '1')

    def test_empty_download_queue_offers_parse_shortcut(self):
        page = self.window.dl_page
        page.refresh([])
        self.assertEqual(page.run_empty_title.text(), '队列还是空的')
        self.assertFalse(page.btn_start.isEnabled())
        self.assertFalse(page.btn_pause.isEnabled())
        self.assertFalse(page.btn_clear.isEnabled())
        page.run_empty_button.click()
        self.assertIs(self.window.stackedWidget.currentWidget(), self.window.parse_page)

    def test_sort_changes_display_order_without_reordering_download_queue(self):
        self.window.tasks = [self.task(1, 'zulu.mp4'), self.task(2, 'alpha.mp4')]
        self.window.dl_page.refresh(self.window.tasks)
        self.window.sort_tasks('名称')
        self.assertEqual(self.visible_ids(self.window.dl_page.run_box), [2, 1])
        self.assertEqual([t['id'] for t in self.window.tasks], [1, 2])

    # ---------- 任务行配色 / 队列可读性 ----------

    def test_video_card_text_colors_readable_in_dark_and_light(self):
        from PySide6.QtGui import QColor

        card = app_module.VideoCard({
            'title': '卡片标题可读性测试', 'up': '测试UP主', 'duration': 30,
            'cover': '',
        }, 0)
        try:
            title_dark = QColor(card.title_label.darkColor).lightness()
            title_light = QColor(card.title_label.lightColor).lightness()
            up_dark = QColor(card.up_label.darkColor).lightness()
            up_light = QColor(card.up_label.lightColor).lightness()
            self.assertGreaterEqual(title_dark, 200, '深色主题卡片标题必须够亮')
            self.assertLessEqual(title_light, 80, '浅色主题卡片标题必须够暗')
            self.assertGreaterEqual(up_dark, 140, '深色主题卡片UP名必须够亮')
            self.assertLessEqual(up_light, 130, '浅色主题卡片UP名必须够暗')
        finally:
            card.deleteLater()

    def test_task_row_text_colors_readable_in_dark_and_light(self):
        """任务行标题/副标题必须两种主题下都看得清（浅色主题色在前、深色主题色在后）。"""
        from PySide6.QtGui import QColor

        row = app_module.TaskRow(self.task(70, 'readable.mp4'), self.window)
        try:
            title_dark = QColor(row.title.darkColor).lightness()
            title_light = QColor(row.title.lightColor).lightness()
            meta_dark = QColor(row.meta.darkColor).lightness()
            meta_light = QColor(row.meta.lightColor).lightness()
            self.assertGreaterEqual(title_dark, 200, '深色主题下标题必须接近白色')
            self.assertLessEqual(title_light, 80, '浅色主题下标题必须接近黑色')
            self.assertGreaterEqual(meta_dark, 150, '深色主题下副标题必须够亮')
            self.assertLessEqual(meta_light, 130, '浅色主题下副标题必须够暗')
        finally:
            row.deleteLater()

    def test_waiting_task_shows_queue_hint_instead_of_zero_bytes(self):
        queued = self.task(71, 'queued.mp4', status='wait', size=0)
        row = app_module.TaskRow(queued, self.window)
        try:
            row.update_task(queued)
            text = row.meta.text()
            self.assertIn('排队中', text)
            self.assertNotIn('0 B', text)
        finally:
            row.deleteLater()

    # ---------- 重试退避与停滞看门狗 ----------

    def test_task_retry_plan_backs_off_then_gives_up(self):
        task = self.task(80, 'retry.mp4', status='running')
        task.pop('tries', None)
        now = 1_000_000.0
        self.assertEqual(app_module.task_retry_plan(task, now), 'wait')
        self.assertEqual(task['status'], 'wait')
        self.assertEqual(task['tries'], 1)
        self.assertGreater(task['retry_at'], now)
        self.assertGreaterEqual(task['retry_delay'], 1)
        for _ in range(app_module.MAX_TRIES - 1):
            app_module.task_retry_plan(task, now)
        self.assertEqual(task['status'], 'fail')
        self.assertEqual(task['retry_at'], 0)

    def test_stalled_running_task_is_requeued_and_frees_slot(self):
        import time as _time

        dead = self.task(81, 'stalled.mp4', status='running')
        dead['beat'] = _time.time() - (app_module.STALL_LIMIT + 60)
        self.window.tasks = [dead]
        ev = app_module.threading.Event()
        self.window.stop_flags[81] = ev
        self.assertEqual(self.window.reap_stalled(), 1)
        self.assertEqual(dead['status'], 'wait')
        self.assertTrue(ev.is_set(), '停滞任务必须被要求停止以释放并发位')
        self.assertGreater(dead['retry_at'], _time.time())
        self.window.stop_flags.pop(81, None)

    def test_tick_skips_tasks_waiting_for_retry_and_starts_ready_ones(self):
        import time as _time

        cooling = self.task(82, 'cooling.mp4', status='wait')
        cooling['retry_at'] = _time.time() + 300
        ready = self.task(83, 'ready.mp4', status='wait')
        ready['retry_at'] = 0
        self.window.tasks = [cooling, ready]
        self.window.settings['parallel'] = 1
        with mock.patch.object(self.window, 'start_task') as start_task:
            self.window.tick()
        started = [c.args[0]['id'] for c in start_task.call_args_list]
        self.assertEqual(started, [83])

    def test_corrupt_tasks_file_recovers_backup_and_preserves_broken_copy(self):
        path = app_module.TASKS_PATH
        backup_path = path + '.bak'
        old_main = open(path, 'rb').read() if os.path.exists(path) else None
        old_backup = open(backup_path, 'rb').read() if os.path.exists(backup_path) else None
        broken_path = None
        try:
            with open(backup_path, 'w', encoding='utf-8') as f:
                import json as _json
                _json.dump([{'id': 987, 'status': 'done', 'title': 'backup'}], f)
            with open(path, 'w', encoding='utf-8') as f:
                f.write('{bad json')
            got = app_module.load_tasks()
            self.assertEqual([(t['id'], t['status']) for t in got], [(987, 'done')])
            broken = [p for p in os.listdir(os.path.dirname(path))
                      if p.startswith('tasks.json.broken_')]
            self.assertTrue(broken, '损坏主文件要保留为 broken 副本')
            broken_path = os.path.join(os.path.dirname(path), broken[-1])
            self.assertEqual(open(broken_path, encoding='utf-8').read(), '{bad json')
        finally:
            for p, content in ((path, old_main), (backup_path, old_backup)):
                if content is None:
                    if os.path.exists(p): os.remove(p)
                else:
                    with open(p, 'wb') as f: f.write(content)
            if broken_path and os.path.exists(broken_path): os.remove(broken_path)

    def test_run_task_directory_creation_failure_sets_failed_and_frees_slot(self):
        task = self.task(988, 'blocked.mp4', status='running')
        self.window.tasks = [task]
        self.window.stop_flags[task['id']] = app_module.threading.Event()
        with mock.patch.object(app_module.os, 'makedirs', side_effect=PermissionError('denied')):
            self.window.run_task(task, app_module.threading.Event())
        self.assertEqual(task['status'], 'fail')
        self.assertNotIn(task['id'], self.window.stop_flags)
        self.assertTrue(task.get('msg'))

    def test_load_tasks_auto_resumes_interrupted_work(self):
        """重启后应自动接着下：中断的（running/pause）、旧版误报的 fail 都回队列；
        只有用户自己按过暂停的、以及新版真实失败过的保持原样。"""
        import json as _json

        path = app_module.TASKS_PATH
        backup = None
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                backup = f.read()
        sample = [
            {'id': 1, 'status': 'running', 'title': 'interrupted'},
            {'id': 2, 'status': 'pause', 'title': 'paused-by-restart'},
            {'id': 3, 'status': 'pause', 'title': 'paused-by-user', 'user_paused': True},
            {'id': 4, 'status': 'fail', 'title': 'legacy-fail'},
            {'id': 5, 'status': 'fail', 'title': 'real-fail', 'last_error': 'HTTP 404'},
            {'id': 6, 'status': 'done', 'title': 'finished'},
            {'id': 7, 'status': 'wait', 'title': 'never-started'},
        ]
        try:
            with open(path, 'w', encoding='utf-8') as f:
                _json.dump(sample, f, ensure_ascii=False)
            got = {t['id']: t['status'] for t in app_module.load_tasks()}
            self.assertEqual(got, {1: 'wait', 2: 'wait', 3: 'pause', 4: 'wait',
                                   5: 'fail', 6: 'done', 7: 'wait'})
        finally:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(backup if backup is not None else '[]')

    def test_pause_task_marks_user_paused_so_restart_keeps_it_paused(self):
        t = self.task(90, 'paused.mp4', status='wait')
        self.window.tasks = [t]
        self.window.pause_task(90)
        self.assertEqual(t['status'], 'pause')
        self.assertTrue(t.get('user_paused'))
        self.window.resume_all()
        self.assertEqual(t['status'], 'wait')
        self.assertFalse(t.get('user_paused'))

    def test_legacy_task_missing_fields_is_normalized(self):
        """旧版本写下的任务可能缺字段，下载前必须补默认值，否则 KeyError 白烧重试次数。"""
        legacy = {'id': 9, 'title': 'old.mp4', 'status': 'wait',
                  'save_path': r'F:\视频下载\old.mp4'}
        app_module.normalize_task(legacy)
        for key, expected in (('kind', 'video'), ('bvid', ''), ('cid', None),
                              ('qn', 0), ('codec', 'auto'), ('audio_id', 0),
                              ('container', 'mp4')):
            self.assertEqual(legacy[key], expected, key)

    def test_friendly_error_distinguishes_cdn_rejection_from_missing_video(self):
        msg = app_module.friendly_error(
            app_module.BiliError('下载失败：HTTP Error 404: Not Found'))
        self.assertNotIn('视频不存在', msg)
        self.assertTrue('CDN' in msg or '拒绝' in msg)
        missing = app_module.friendly_error(app_module.BiliError('接口错误 code=-404 啥都木有'))
        self.assertIn('视频不存在', missing)


    # ---------- 收藏页提速 / 数据迁移 / 品牌 ----------

    def test_video_card_uses_lightweight_labels_not_fluent_labels(self):
        from PySide6.QtGui import QColor
        from qfluentwidgets import BodyLabel, CaptionLabel
        card = app_module.VideoCard({
            'title': '轻量标签', 'up': 'UP', 'duration': 10, 'cover': '',
        }, 0)
        try:
            self.assertIsInstance(card.title_label, app_module.CardLabel)
            self.assertIsInstance(card.up_label, app_module.CardLabel)
            self.assertNotIsInstance(card.title_label, BodyLabel)
            self.assertNotIsInstance(card.up_label, CaptionLabel)
            self.assertEqual(QColor(card.title_label.darkColor).lightness() >= 200, True)
            self.assertEqual(QColor(card.title_label.lightColor).lightness() <= 80, True)
        finally:
            card.deleteLater()

    def test_render_twenty_cards_is_fast(self):
        page = self.window.fav_page
        saved_items = list(page.items)
        saved_checked = set(page.checked)
        try:
            page.items = [{'bvid': 'BVfast%d' % i, 'title': '卡片 %d' % i,
                           'up': 'UP', 'duration': 30, 'cover': ''}
                          for i in range(20)]
            t0 = time.perf_counter()
            page.render('第 1 页 · 共 20 个')
            elapsed = time.perf_counter() - t0
            self.assertEqual(len(page.card_map), 20)
            # 旧版 20 张卡片要 0.7~1.0s（40 个 qfluent 标签各读多份 QSS 文件）
            self.assertLess(elapsed, 0.4, '渲染 20 张卡片过慢：%.3fs' % elapsed)
        finally:
            page.items = saved_items
            page.checked = saved_checked

    def test_client_api_requests_are_not_globally_serialized(self):
        client = app_module.BiliClient()

        def fake_get(url, referer=None, **kw):
            time.sleep(0.2)
            return 200, '{"code":0,"data":{}}', {}

        client._get = fake_get
        threads = [threading.Thread(target=client._api,
                                    args=('https://api.bilibili.com/x/%d' % i,))
                   for i in (1, 2)]
        t0 = time.perf_counter()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.35, '接口请求应能并行（旧版全局锁会串行 ~0.4s）')

    def test_cover_loader_memory_and_disk_cache_dedup_url(self):
        calls = []

        class FakeClient:
            def _get(self, url, binary=False, **kw):
                calls.append(url)
                return 200, b'\x89PNG\r\n\x1a\n' + b'0' * 16, {}

        cache_dir = os.path.join(TEST_DATA, 'cover_cache_mem')
        shutil.rmtree(cache_dir, ignore_errors=True)
        loader = app_module.CoverLoader(FakeClient(), cache_dir=cache_dir)
        loader2 = None
        try:
            got = []
            loader.loaded.connect(lambda k, b: got.append(k))
            url = 'https://i0.hdslb.com/bfs/archive/abc.jpg'
            loader.request('K1', url, size=(216, 121))
            deadline = time.time() + 5
            while 'K1' not in got and time.time() < deadline:
                self.qt_app.processEvents()
                time.sleep(0.01)
            self.assertEqual(got, ['K1'])
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0].endswith('abc.jpg@216w_121h_1c.png'))
            # 同 URL 不同卡片 key：命中内存缓存，不再发请求
            loader.request('K2', url, size=(216, 121))
            self.assertEqual(got, ['K1', 'K2'])
            self.assertEqual(len(calls), 1)
            # 新实例（模拟重启）：磁盘缓存命中，同步 emit，不再发请求
            loader2 = app_module.CoverLoader(FakeClient(), cache_dir=cache_dir)
            got2 = []
            loader2.loaded.connect(lambda k, b: got2.append(k))
            loader2.request('K3', url, size=(216, 121))
            self.assertEqual(got2, ['K3'])
            self.assertEqual(len(calls), 1)
        finally:
            loader.shutdown()
            if loader2 is not None:
                loader2.shutdown()

    def test_cover_loader_worker_pool_is_bounded(self):
        self.assertLessEqual(app_module.CoverLoader.MAX_WORKERS, 12)
        self.assertGreaterEqual(app_module.CoverLoader.MAX_WORKERS, 4)

        class SlowClient:
            def _get(self, url, binary=False, **kw):
                time.sleep(0.02)
                return 200, b'\x89PNG' + b'1' * 8, {}

        cache_dir = os.path.join(TEST_DATA, 'cover_cache_pool')
        shutil.rmtree(cache_dir, ignore_errors=True)
        loader = app_module.CoverLoader(SlowClient(), cache_dir=cache_dir)
        try:
            for i in range(30):
                loader.request('W%d' % i, 'https://i0.hdslb.com/x/%d.jpg' % i,
                               size=(8, 8))
            self.assertLessEqual(len(loader._workers),
                                 app_module.CoverLoader.MAX_WORKERS)
        finally:
            loader.shutdown()

    def test_favorite_page_reuses_cache_and_prefetches_next(self):
        page = self.window.fav_page
        media_id = 999001
        res1 = {'items': [{'bvid': 'BV1', 'title': 'a', 'cover': ''}],
                'has_more': True, 'total': 2}
        res2 = {'items': [{'bvid': 'BV2', 'title': 'b', 'cover': ''}],
                'has_more': False, 'total': 2}
        calls = []

        def fake_items(mid, pn=1, ps=20, keyword='', order='mtime'):
            calls.append((mid, pn, ps, keyword, order))
            return res2 if pn == 2 else res1

        key1 = page._page_key(media_id, 'fav', 1, '', 'mtime')
        key2 = page._page_key(media_id, 'fav', 2, '', 'mtime')
        page._page_cache.pop(key1, None)
        page._page_cache.pop(key2, None)
        page._prefetching.clear()
        page.cat = 'fav'
        page.media_id = media_id
        page.search_edit.clear()
        page.order_box.setCurrentText('按收藏时间')
        with mock.patch.object(self.window.client, 'get_fav_items',
                               side_effect=fake_items), \
             mock.patch.object(page, 'render') as render:
            page.load_page(1)
            deadline = time.time() + 5
            while key2 not in page._page_cache and time.time() < deadline:
                self.qt_app.processEvents()
                time.sleep(0.01)
            self.assertIn(key2, page._page_cache, '下一页应被后台预取进缓存')
            self.assertEqual(len([c for c in calls if c[1] == 2]), 1)
            self.assertTrue(render.called)
            # 再进第 1 页：缓存命中，不再请求
            n_before = len(calls)
            page.load_page(1)
            self.assertEqual(len(calls), n_before)
            # 翻到第 2 页：预取缓存命中，不再请求
            page.load_page(2)
            self.assertEqual(len(calls), n_before)
        page._page_cache.pop(key1, None)
        page._page_cache.pop(key2, None)

    def test_show_entering_favorites_loads_folders_once(self):
        page = self.window.fav_page
        saved_logged = self.window.logged_nav
        saved_loaded = page._loaded_once
        saved_folders = page.folders
        self.window.logged_nav = {'uname': '测试账号', 'mid': 1}
        page._loaded_once = False
        page.folders = []
        try:
            with mock.patch.object(page, 'load_folders') as load_folders, \
                 mock.patch.object(page, 'build_side'), \
                 mock.patch.object(page, 'select_side'):
                page.ensure_loaded()
                page.ensure_loaded()
            load_folders.assert_called_once_with()
        finally:
            self.window.logged_nav = saved_logged
            page._loaded_once = saved_loaded
            page.folders = saved_folders

    def test_migrate_legacy_data_copies_missing_files_without_deleting(self):
        base = tempfile.mkdtemp(prefix='legacy_mig_', dir=TEST_DATA)
        legacy = os.path.join(base, '冰魄的B站视频下载助手')
        new = os.path.join(base, 'bingpopo-gui')
        os.makedirs(legacy)
        os.makedirs(new)
        for name, content in (('settings.json', '{"a":1}'), ('cookies.json', '[]'),
                              ('history.json', '{}'), ('tasks.json', '[]'),
                              ('other.txt', 'x')):
            with open(os.path.join(legacy, name), 'w', encoding='utf-8') as f:
                f.write(content)
        with open(os.path.join(new, 'settings.json'), 'w', encoding='utf-8') as f:
            f.write('{"new":1}')
        copied = app_module.migrate_legacy_data(new, legacy)
        self.assertEqual(sorted(copied),
                         ['cookies.json', 'history.json', 'tasks.json'])
        with open(os.path.join(new, 'settings.json'), encoding='utf-8') as f:
            self.assertEqual(f.read(), '{"new":1}')
        self.assertFalse(os.path.exists(os.path.join(new, 'other.txt')))
        self.assertTrue(os.path.isfile(os.path.join(legacy, 'cookies.json')),
                        '旧目录文件不能删除')
        self.assertEqual(app_module.migrate_legacy_data(new, legacy), [])

    def test_branding_and_data_dir(self):
        self.assertEqual(app_module.APP_TITLE, '冰魄魄 GUI')
        self.assertNotIn('冰魄的B站视频下载助手', app_module.APP_TITLE)
        self.assertTrue(os.path.normpath(app_module.DATA_DIR).endswith('bingpopo-gui'))
        self.assertNotIn('I:\\冰魄下载', app_module.DEFAULT_SETTINGS['download_dir'])
        self.assertEqual(self.window.windowTitle(),
                         '冰魄魄 GUI v%s' % app_module.APP_VERSION)


if __name__ == '__main__':
    unittest.main(verbosity=2)
