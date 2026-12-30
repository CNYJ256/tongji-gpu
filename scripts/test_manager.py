"""Offline lifecycle tests. No browser or portal required."""
from contextlib import nullcontext, redirect_stderr
import io
import errno
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import jobs
import manager
import tongji


class Login(unittest.TestCase):
    def test_browser_login(self):
        page = Mock(url=tongji.IAM_PAGE)
        page.wait_for_timeout.side_effect = lambda ms: setattr(page, 'url', tongji.PORTAL)
        with patch.object(tongji, 'password_login') as terminal, patch.object(
                tongji, 'protect_state') as save, patch.object(tongji, 'button'):
            tongji.wait_login(page, tongji.parse(['login', '--browser-login']))
            terminal.assert_not_called()
            save.assert_called_once_with(page.context, page)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            tongji.parse(['login', '--browser-login', '--headless'])

    def test_redirect_during_input(self):
        page = Mock(url=tongji.IAM_PAGE)
        page.locator.return_value.count.return_value = 1
        def redirect(prompt):
            page.url = tongji.PORTAL
            return ''
        with patch('sys.stdin.isatty', return_value=True), patch('builtins.input', side_effect=redirect), patch(
                'getpass.getpass') as password:
            tongji.password_login(page)
            password.assert_not_called()
        page.url = tongji.IAM_PAGE
        with patch('sys.stdin.isatty', return_value=True), patch('builtins.input', return_value='demo'), patch(
                'getpass.getpass', side_effect=redirect):
            tongji.password_login(page)
        page.locator.return_value.locator.return_value.fill.assert_not_called()

    def test_closed_window(self):
        page = Mock(url=tongji.IAM_PAGE)
        page.goto.side_effect = tongji.BrowserError('closed')
        with self.assertRaisesRegex(RuntimeError, '登录窗口已关闭'):
            tongji.wait_login(page, tongji.parse(['login']))


class Lifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.o = tongji.parse(['watch', '--job', 'a'*32, '--workspace', tmp.name])
        self.o.instance, self.o.task, self.o.cwd = 'notebook-x', 'example', 'code/train'
        self.tj = Mock(STATE=self.root/'state', BrowserError=tongji.BrowserError,
                       instance_lock=lambda *a, **k: nullcontext(),
                       record_path=tongji.record_path)
        self.tj.stopped.return_value = False
        self.tj.started_at.return_value = 'boot'
        self.page = Mock()
        self.job = dict(job_id=self.o.job, instance=self.o.instance, task=self.o.task,
                        stamp='boot', cwd=self.o.cwd, auto_stop=True)
        self.owner = manager.owner_path(self.tj, self.o.instance)
        self.owner.parent.mkdir()
        manager.save(self.owner, self.job)
        manager.save(tongji.record_path(self.root, self.o.job, 'jobs'), self.job)
        self.done = dict(job_id=self.o.job, state='succeeded', exit_code=0)
        for p in (patch.object(manager, 'bridge', return_value=nullcontext((None, Mock()))),
                  patch.object(manager.time, 'sleep'), patch.object(jobs, 'logs')):
            p.start()
            self.addCleanup(p.stop)

    def watch(self):
        manager.watch(self.tj, self.page, self.o, self.job)

    def test_reconnect_and_parent_lock(self):
        self.o.report = Mock()
        with patch.object(tongji, 'STATE', self.tj.STATE), patch(
                'msvcrt.locking', side_effect=[OSError(errno.EACCES, 'busy')]*40 + [None, None]), patch.object(
                jobs, 'inspect_job', side_effect=[ConnectionError(), self.done]):
            self.tj.instance_lock = tongji.instance_lock
            self.watch()
        self.o.report.assert_called_with('waiting')
        self.tj.release.assert_called_once_with(self.page, self.o, 'boot', None)
        self.assertFalse(self.owner.exists())

    def test_lock_error_not_retried(self):
        with patch.object(tongji, 'STATE', self.tj.STATE), patch(
                'msvcrt.locking', side_effect=OSError(errno.EBADF, 'invalid')) as locking, patch.object(
                jobs, 'inspect_job', return_value=self.done), self.assertRaises(OSError):
            self.tj.instance_lock = tongji.instance_lock
            self.watch()
        locking.assert_called_once()
        self.tj.release.assert_not_called()

    def test_duplicate_watch_preserves_completion(self):
        path = tongji.record_path(self.root, self.o.job, 'watch')
        with patch.object(jobs, 'inspect_job', return_value=self.done), manager.watch_status(self.tj, self.o):
            self.watch()
        completed = path.read_bytes()
        self.assertTrue(json.loads(completed)['stop_confirmed'])
        with self.assertRaises(RuntimeError), manager.watch_status(self.tj, self.o):
            self.fail()
        self.assertEqual(completed, path.read_bytes())

    def test_watch_lock_and_sanitized_status(self):
        with patch.object(tongji, 'STATE', self.tj.STATE):
            with self.assertRaisesRegex(ValueError, 'secret'), manager.watch_status(tongji, self.o):
                with self.assertRaises(RuntimeError), manager.watch_status(tongji, self.o):
                    self.fail()
                raise ValueError('secret')
        raw = tongji.record_path(self.root, self.o.job, 'watch').read_text(encoding='utf8')
        self.assertNotIn('secret', raw)
        self.assertEqual(json.loads(raw)['error'], 'ValueError')

    def test_ambiguous_status(self):
        for info in (dict(self.done, state='lost'), dict(self.done, job_id='b'*32)):
            with patch.object(jobs, 'inspect_job', return_value=info), self.assertRaises(RuntimeError):
                self.watch()
        with patch.object(jobs, 'inspect_job', side_effect=ConnectionError()) as query:
            with self.assertRaises(ConnectionError):
                self.watch()
            self.assertEqual(query.call_count, 4)
        self.tj.started_at.return_value = 'restarted'
        with self.assertRaises(RuntimeError):
            self.watch()
        self.tj.release.assert_not_called()

    def test_owner_changes_during_watch(self):
        def inspect(*args, **kwargs):
            manager.save(self.owner, dict(self.job, job_id='b'*32))
            return self.done
        with patch.object(jobs, 'inspect_job', inspect), self.assertRaises(RuntimeError):
            self.watch()
        self.tj.release.assert_not_called()

    def test_launch_ack_lost(self):
        self.o.command, self.o.cmd = 'run', 'true'
        self.owner.unlink()
        with patch.object(jobs, 'launch', side_effect=ConnectionError()), self.assertRaises(ConnectionError):
            manager.submit(self.tj, self.page, Mock(), self.o, 'boot')
        self.tj.release.assert_not_called()
        manager.check_owner(self.tj, manager.load_job(self.tj, self.o))

    def test_setup_failed_before_launch(self):
        self.o.command, self.o.requirements = 'run', 'requirements.txt'
        self.owner.unlink()
        with patch.object(jobs, 'setup', side_effect=RuntimeError()), self.assertRaises(RuntimeError):
            manager.submit(self.tj, self.page, Mock(), self.o, 'boot')
        self.tj.release.assert_called_once_with(self.page, self.o, 'boot', None)
        self.assertFalse(self.owner.exists())

    def test_timeout_confirmed_stopped(self):
        path = tongji.record_path(self.root, self.o.job, 'watch')
        with patch.object(jobs, 'inspect_job', return_value=dict(self.done, state='timeout')), \
                self.assertRaises(RuntimeError), manager.watch_status(self.tj, self.o):
            self.assertEqual(json.loads(path.read_text())['state'], 'started')
            self.watch()
        status = json.loads(path.read_text())
        self.assertTrue(status['stop_confirmed'])
        self.assertEqual(status['job_state'], 'timeout')

    def test_manual_controls(self):
        for command in ('setup', 'exec', 'upload', 'run', 'resume'):
            self.o.command = command
            with self.assertRaises(RuntimeError):
                manager.operate(self.tj, self.page, self.o, False)
        for command in ('stop', 'delete'):
            manager.save(self.owner, self.job)
            self.o.command = command
            manager.operate(self.tj, self.page, self.o, False)
            self.assertFalse(self.owner.exists())

    def test_preflight(self):
        args = ['run', '--task', 'test', '--cmd', 'true']
        self.assertTrue(tongji.parse(args).managed)
        for cwd in ('output/test', 'code/../x', 'code/COM1', 'code//x'):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                tongji.parse(args + ['--cwd', cwd])


if __name__ == '__main__':
    unittest.main()
