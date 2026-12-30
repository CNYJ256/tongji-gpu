"""Reproduce the authenticated end-to-end test. One short GPU allocation."""
import csv
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from csv_example import generate

ROOT = Path(__file__).resolve().parent
TARGET = []


def invoke(*args, check=True):
    command = [sys.executable, '-u', str(ROOT/'tongji.py'), *map(str,args), '--remember', *TARGET]
    lines = []
    with subprocess.Popen(command, env=dict(os.environ,PYTHONIOENCODING='utf-8'),
                          stdout=subprocess.PIPE, encoding='utf-8') as proc:
        for line in proc.stdout:
            print(line, end='',flush=True)
            lines.append(line)
    if check and proc.returncode:
        raise SystemExit(proc.returncode)
    return proc.returncode, ''.join(lines)


def main():
    if invoke('status','--headless',check=False)[0]:
        invoke('status')
    _, before = invoke('status','--headless')
    if '已停止' not in before:
        raise SystemExit('请先确认测试实例已停止')
    with tempfile.TemporaryDirectory(prefix='tongji-example-') as tmp:
        data = Path(tmp)/'example.csv'
        generate(data)
        digest = hashlib.sha256(data.read_bytes()).hexdigest()
        _, upload = invoke('upload','--data',data,'--headless','--upload-timeout','180')
        match = re.search(r'--remote-data (tj-[a-f0-9]+\.csv) --digest ([a-f0-9]{64})',upload)
        if not match or digest!=match[2]:
            raise SystemExit('无法验证上传记录')
        dest=Path.cwd()/'artifacts'/'tongji-gpu'
        try:
            _, trained=invoke('run','--script',ROOT/'csv_example.py','--remote-data',match[1],
                              '--digest',digest,'--timeout','180','--out',dest,'--headless')
        finally:
            _, after = invoke('status','--headless')
            if '已停止' not in after:
                raise SystemExit('请立即检查 GPU 实例状态！')
        if not ('samples 80000 GPU' in trained and digest in trained and '权重校验一致' in trained):
            raise SystemExit('未收到全部训练校验结果')
        pt=re.search(r'output/(pw-[a-f0-9]+\.pt)',trained)
        if not pt:
            raise SystemExit('未收到模型文件名')
        import torch
        model = torch.nn.Linear(8,2)
        model.load_state_dict(torch.load(dest/pt[1],map_location='cpu',weights_only=True))
        with data.open(encoding='utf-8') as f:
            rows = torch.tensor([[float(v) for v in row] for row in csv.reader(f)])
        with torch.no_grad():
            scores = model(rows[:,:8])
            if not torch.isfinite(scores).all():
                raise SystemExit('非有限输出')
            acc = (scores.argmax(1)==rows[:,8]).float().mean().item()
        print(f'本机加载成功，训练集准确率 {acc:.2%}。模型位置 {dest/pt[1]}')

if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task',required=True,help='训练工作台中的任务名')
    parser.add_argument('--instance',required=True,help='任务名旁显示的实例 ID')
    TARGET.extend(['--task',parser.parse_args().task,'--instance',parser.parse_args().instance])
    main()

