"""Serve the ECG site privately through Tailscale on Windows."""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from urllib.request import build_opener, ProxyHandler

ROOT = Path(__file__).resolve().parent
LOCAL = 'http://127.0.0.1:8000'
TS = Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Tailscale/tailscale.exe'


def tailscale(*args):
    cli = str(TS) if TS.is_file() else shutil.which('tailscale')
    if not cli:
        raise SystemExit('请先安装 Tailscale 并登录。')
    return subprocess.check_output([cli, *args], encoding='utf-8', timeout=15)


def project_ready():
    try:
        with build_opener(ProxyHandler({})).open(LOCAL + '/openapi.json', timeout=2) as response:
            paths = json.load(response)['paths']
            return all('/api/v1/' + name in paths for name in ('auth/login', 'family/grants', 'records/{identifier}'))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def check_mapping(config, host):
    if not config:
        return False
    if any((config.get('AllowFunnel') or {}).values()):
        raise SystemExit('检测到公网 Funnel，请先检查 tailscale funnel status。未修改配置。')
    entry = (config.get('Web') or {}).get(host + ':443', {})
    if entry.get('Handlers', {}).get('/', {}).get('Proxy', '').rstrip('/') == LOCAL:
        return True
    raise SystemExit('已有其他 Serve 配置，请先检查 tailscale serve status。未覆盖其他服务。')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--off', action='store_true', help='关闭本项目的私有 HTTPS 转发')
    args = parser.parse_args()
    status = json.loads(tailscale('status', '--json'))
    if status.get('BackendState') != 'Running':
        raise SystemExit('请在电脑的 Tailscale 客户端完成登录并连接，然后重新运行本命令。')
    name = (status.get('Self') or {}).get('DNSName', '').rstrip('.')
    if not name:
        raise SystemExit('未获得设备域名，请检查 Tailscale 的 MagicDNS 设置。')
    configured = check_mapping(json.loads(tailscale('serve', 'status', '--json')), name)
    if args.off:
        if configured:
            subprocess.run([str(TS) if TS.is_file() else 'tailscale', 'serve', '--https=443', 'off'], check=True)
        print('本项目的远程转发已关闭。')
        return
    if not project_ready():
        with socket.socket() as s:
            if s.connect_ex(('127.0.0.1', 8000)) == 0:
                raise SystemExit('8000 端口正在使用，未识别到心电项目。')
        server = subprocess.Popen([sys.executable, str(ROOT / 'run_pc.py')], cwd=ROOT)
    else:
        server = None
    try:
        if server:
            for _ in range(100):
                if server.poll() is not None:
                    raise SystemExit('心电项目启动失败，请检查上方提示。')
                if project_ready():
                    break
                time.sleep(.3)
            else:
                raise SystemExit('项目启动超时。')
        if not configured:
            subprocess.run([str(TS) if TS.is_file() else 'tailscale', 'serve', '--bg', LOCAL], check=True)
        if not check_mapping(json.loads(tailscale('serve', 'status', '--json')), name):
            raise SystemExit('未检测到 HTTPS 转发，请按 Tailscale 提示启用 Serve。')
        print(f'电脑本机：{LOCAL}\n手机访问：https://{name}/', flush=True)
        print('转发会保留。停用时另开终端运行 .\\.venv-run\\Scripts\\python.exe run_remote.py --off', flush=True)
        if server:
            server.wait()
    finally:
        if server and server.poll() is None:
            server.terminate()
            server.wait()


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        sys.exit(f'Tailscale 命令未完成，请检查客户端或网页授权。{exc}')
