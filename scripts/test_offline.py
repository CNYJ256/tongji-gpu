"""Run offline regression checks with the project's Python environment and Google Chrome."""
import hashlib
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright
import tongji as tj


def test_sso(browser):
    page = browser.new_page()
    page.set_default_timeout(3000)
    page.route("**/*", lambda r: r.fulfill(content_type='text/html; charset=utf-8', body="""
        <form id="authen1Form" action="/idp/AuthnEngine" method="post">
          <input name="j_username"><input type=password name="j_password">
          <button type=button onclick="this.textContent='OK'">登录</button>
        </form>"""))
    page.goto(tj.IAM_PAGE)
    with patch('sys.stdin.isatty',return_value=True), patch('builtins.input',return_value='demo'), \
            patch('getpass.getpass',return_value='test-only'):
        tj.password_login(page)
        assert tj.button(page,'OK').is_visible()
        page.goto('https://example.invalid/')
        try:
            tj.password_login(page)
        except RuntimeError:
            pass
        else:
            raise AssertionError('accepted wrong login origin')
    page.close()
    print('mock login and wrong-origin rejection OK')


def test_state(browser, tmp):
    with patch.object(tj,'STATE',tmp/'sample.bin'):
        for i in range(2):
            ctx=tj.open_context(browser,True)
            ctx.route('**/*', lambda r:r.fulfill(content_type='text/html; charset=utf-8',body='<div>test</div>'))
            page=ctx.new_page()
            page.goto(tj.PORTAL)
            if not i:
                page.evaluate("localStorage.setItem('demo','mock-data-4917');document.cookie='test=mock-cookie-218; path=/; secure'")
                page.evaluate("sessionStorage.setItem('demo_tab','mock-tab-4917')")
                original=page
                page=ctx.new_page()
                page.goto(tj.IAM_PAGE)
                page.evaluate("localStorage.setItem('demo','mock-iam')")
                tj.protect_state(ctx,original)
                assert b'mock-' not in tj.STATE.read_bytes()
                assert all(x['origin']=='https://agi.tongji.edu.cn' for x in tj.recall_state()['origins'])
            else:
                assert page.evaluate("sessionStorage.getItem('demo_tab')==='mock-tab-4917'")
                assert page.evaluate("localStorage.getItem('demo')==='mock-data-4917' && document.cookie.includes('mock-cookie-218')")
            ctx.close()
    print('mock DPAPI session round-trip and identity-provider exclusion OK')


def test_upload(browser, tmp):
    data=tmp/'test.csv'
    data.write_bytes(b'2,3,1\n')
    opts=tj.parse(['upload','--data',str(data),'--task','test-task','--instance','notebook-test'])
    tj.check_data(opts)
    assert opts.digest == hashlib.sha256(data.read_bytes()).hexdigest()
    page=browser.new_page()
    page.set_default_timeout(3000)
    page.route('**/*',lambda r:r.fulfill(content_type='text/html; charset=utf-8',body="""
      <button>我的文件</button><h1>我的文件</h1><button onclick="document.querySelector('dialog').showModal()">上传文件</button>
      <dialog aria-label="上传文件到 my-files"><input type=file hidden onchange="localStorage.setItem('uploaded',this.files[0].name); document.querySelector('td').textContent=this.files[0].name;">
      </dialog><table><tr><td></td></tr></table><script>document.querySelector('td').textContent=localStorage.getItem('uploaded')||''</script>"""))
    page.goto(tj.PORTAL)
    tj.upload_data(page,opts)
    page.close()
    (tmp/'my-files').mkdir()
    f=tmp/'my-files'/opts.remote_data
    f.write_bytes(data.read_bytes())
    with patch.object(Path,'home',return_value=tmp), patch.dict(os.environ):
        exec(tj.prepare_data(opts), dict(Path=Path,os=os,hashlib=hashlib))
        assert os.environ['TONGJI_DATA']==str(f.resolve())
        f.write_bytes(b'wrong')
        try:
            exec(tj.prepare_data(opts), dict(Path=Path,os=os,hashlib=hashlib))
        except IOError:
            pass
        else:
            raise AssertionError('checksum mismatch not rejected')
    print('mock upload and checksum mismatch rejection OK')


def test_project_isolation(tmp):
    import subprocess
    import sys
    with patch.object(tj, 'STATE', tmp/'app'/'agi-session.bin'):
        assert tj.parse(['status','--task','test-task','--instance','notebook-test']).out == Path.cwd()/'artifacts'/'tongji-gpu'
        assert tj.parse(['status','--instance','notebook-t']).instance == 'notebook-t'
        assert tj.parse(['smoke','--task','new']).instance is None
        for argv in (['status'], ['status','--task','t'], ['smoke']):
            try:
                tj.parse(argv)
            except SystemExit:
                pass
            else:
                raise AssertionError('missing target accepted')
        child = """
from pathlib import Path
import sys
sys.path.insert(0,sys.argv[1])
import tongji as tj
tj.STATE = Path(sys.argv[2])
try:
    with tj.instance_lock('test-run'):
        pass
except RuntimeError:
    sys.exit(21)
"""
        args=[sys.executable,'-B','-c',child,str(Path(tj.__file__).resolve().parent),str(tj.STATE)]
        with tj.instance_lock('test-run'):
            assert subprocess.run(args,cwd=tmp).returncode==21
            with tj.instance_lock('other-instance'):
                pass
        assert subprocess.run(args,cwd=tmp).returncode==0
    print('Project output path, cross-process lock and release OK')


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser=pw.chromium.launch(channel='chrome',headless=True,chromium_sandbox=True)
        test_project_isolation(Path(tmp))
        test_sso(browser)
        test_state(browser,Path(tmp))
        test_upload(browser,Path(tmp))
        browser.close()

