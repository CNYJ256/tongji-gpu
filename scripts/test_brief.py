"""CLI-to-job tests with a temporary workspace and no browser or network."""

from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import jobs
import manager
import tongji


def execute(code):
    output = io.StringIO()
    with redirect_stdout(output):
        exec(code, {})
    return output.getvalue()


class Brief(unittest.TestCase):
    instance = 'notebook-example'
    job = 'b' * 32
    lines = [f'训练 {n}' for n in range(101)]

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        mock = lambda target, **kwargs: stack.enter_context(patch(target, **kwargs))
        mock('tongji.STATE', new=self.root / 'session')
        mock('pathlib.Path.home', return_value=self.root)
        self.browser = mock('tongji.sync_playwright')
        mock('tongji.open_context')
        self.login = mock('tongji.wait_login')
        mock('tongji.resolve_instance', side_effect=self.resolve)
        self.stopped = mock('tongji.stopped', return_value=False)
        mock('tongji.started_at', return_value='boot')
        mock('tongji.start', return_value='boot')
        self.stop = mock('tongji.release')
        mock('manager.bridge', side_effect=lambda *a: nullcontext((None, execute)))
        mock('jobs.launch', side_effect=self.launch)
        self.inspect = mock('jobs.inspect_job', side_effect=self.inspect_job)
        self.spawn = mock('manager.subprocess.Popen')
        self.spawn.return_value.pid = 731
        self.state = 'succeeded'
        self.log = self.write_log(self.job)
        manager.save(tongji.record_path(self.root, self.job, 'jobs'),
                     dict(job_id=self.job, task='demo', instance=self.instance,
                          cwd='code/demo', stamp='boot', auto_stop=False))

    def resolve(self, page, opts):
        opts.task = 'demo'
        return Mock()

    def write_log(self, job):
        path = self.root / 'output/.tongji-jobs' / job / 'train.log'
        path.parent.mkdir(parents=True)
        path.write_bytes(('\n'.join(self.lines) + '\n').encode())
        return path

    def launch(self, execute, job, *args, **kwargs):
        self.write_log(job)
        return dict(job_id=job, state='running', exit_code=None)

    def inspect_job(self, execute, job, monitor=False):
        info = dict(job_id=job, state=self.state, boot='private-boot', ticks='1234',
                    exit_code={'succeeded': 0, 'failed': 7}.get(self.state))
        if monitor:
            info.update(monitor='PID 998 python S\ncard1 VRAM 3/8 MiB')
        return info

    def cli(self, *args, code=0, brief=True):
        argv = ['tongji.py', *args, '--workspace', str(self.root), '--headless']
        if brief:
            argv.append('--brief')
        out, err = io.StringIO(), io.StringIO()
        with patch('sys.argv', argv), redirect_stdout(out), redirect_stderr(err):
            if code:
                with self.assertRaises(SystemExit) as raised:
                    tongji.main()
                self.assertEqual(raised.exception.code, code)
            else:
                tongji.main()
        self.assertNotIn('private-secret', out.getvalue() + err.getvalue())
        if not brief:
            return out.getvalue()
        self.assertEqual(len(out.getvalue().splitlines()), 1, out.getvalue())
        data = json.loads(out.getvalue())
        self.assertEqual(out.getvalue().strip(), json.dumps(data, ensure_ascii=False, separators=(',', ':')))
        self.assertIs(data['ok'], code == 0)
        if code:
            self.assertTrue(data['error'])
        return data

    def test_login_and_status(self):
        self.assertEqual(self.cli('login')['command'], 'login')
        self.stopped.return_value = True
        status = self.cli('status', '--instance', self.instance)
        self.assertEqual(status['state'], 'stopped')
        self.assertEqual(status['instance'], self.instance)
        self.login.side_effect = tongji.BrowserError('redirect?token=private-secret')
        self.cli('login', code=1)

    def test_legacy_modes_rejected_before_browser(self):
        for args in [('smoke', '--task', 'demo'), ('run', '--task', 'demo', '--script', 'main.py'),
                     ('upload', '--data', 'train.csv')]:
            with self.subTest(args=args):
                self.cli(*args, code=2)
        self.browser.assert_not_called()

    def test_log_bounds_and_verbose_default(self):
        args = ('logs', '--job', self.job)
        verbose = self.cli(*args, brief=False)
        self.assertEqual(verbose.splitlines()[-100:], self.lines[-100:])
        for extra, count in [((), 20), (('--lines', '31'), 31)]:
            data = self.cli(*args, *extra)
            self.assertEqual(data['logs'].splitlines(), self.lines[-count:])
            self.assertTrue(data['truncated'])
        self.log.write_bytes(('字' * 4097 + '尾').encode())
        result = self.cli(*args)
        self.assertEqual(result['logs'], '字' * 4095 + '尾')
        self.assertTrue(result['truncated'])
        self.log.write_bytes(('😀' * 4096 + '\r\n').encode())
        self.assertFalse(self.cli(*args)['truncated'])
        self.log.write_bytes(b'x' * (256 * 1024 + 1))
        self.assertTrue(jobs.logs(execute, self.job, limit=300000)['truncated'])
        self.log.write_bytes(b'short\n')
        self.assertFalse(self.cli(*args)['truncated'])

    def test_monitor_omits_internal_process_identity(self):
        self.state = 'running'
        data = self.cli('monitor', '--job', self.job)
        self.assertEqual(data['state'], 'running')
        self.assertIn('VRAM', data['monitor'])
        self.assertNotIn('private-boot', str(data))
        self.assertNotIn('ticks', data)
        self.stop.assert_not_called()

    def test_managed_operations(self):
        args = ('--instance', self.instance)
        with patch('transfer.upload', return_value='f' * 64):
            result = self.cli('upload', *args, '--local', 'file.txt', '--remote', 'code/file.txt')
            self.assertEqual(result['sha256'], 'f' * 64)
        with patch('jobs.setup', return_value='GPU available\nVRAM 3/8 MiB'):
            self.assertIn('GPU available', self.cli('setup', *args)['environment'])
        self.assertFalse(self.cli('exec', *args, '--cmd', 'train')['stop_confirmed'])
        self.stop.assert_not_called()
        self.assertTrue(self.cli('stop', *args)['stop_confirmed'])
        self.stop.assert_called_once()

    def test_detached_is_only_submitted(self):
        self.stopped.return_value = True
        data = self.cli('run', '--instance', self.instance, '--cmd', 'train',
                        '--env', 'TOKEN=private-secret', '--detach')
        self.assertEqual(data['state'], 'submitted')
        self.assertIsNone(data['exit_code'])
        self.assertFalse(data['stop_confirmed'])
        self.assertEqual(data['watcher_pid'], 731)
        self.inspect.assert_not_called()
        self.stop.assert_not_called()
        self.stopped.return_value = False
        watched = self.cli('watch', '--job', data['job'])
        self.assertEqual(watched['state'], 'succeeded')
        self.assertTrue(watched['stop_confirmed'])

    def test_foreground_and_auto_stop(self):
        self.stopped.return_value = True
        args = ('run', '--instance', self.instance, '--cmd', 'train')
        data = self.cli(*args)
        self.assertEqual(data['state'], 'succeeded')
        self.assertTrue(data['stop_confirmed'])
        self.assertEqual(data['logs'].splitlines(), self.lines[-20:])
        self.state = 'failed'
        data = self.cli(*args, '--lines', '3', code=1)
        self.assertEqual(data['logs'].splitlines(), self.lines[-3:])
        self.assertEqual((data['state'], data['exit_code']), ('failed', 7))
        self.assertTrue(data['stop_confirmed'])
        self.assertEqual(self.stop.call_count, 2)

    def test_stop_failure_keeps_training_outcome(self):
        self.stopped.return_value = True
        self.stop.side_effect = tongji.BrowserError('redirect?token=private-secret')
        data = self.cli('run', '--instance', self.instance, '--cmd', 'train', code=1)
        self.assertEqual((data['state'], data['exit_code']), ('succeeded', 0))
        self.assertFalse(data['stop_confirmed'])


if __name__ == '__main__':
    unittest.main()
