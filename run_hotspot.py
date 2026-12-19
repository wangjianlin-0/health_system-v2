"""Phone-hosted Wi-Fi demo with isolated records and a two-address allowlist."""
import argparse
from ipaddress import IPv4Address, IPv4Interface
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent
NETWORK = r"""
foreach ($adapter in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
    if ($adapter.OperationalStatus -ne 'Up' -or $adapter.NetworkInterfaceType -ne 'Wireless80211') {continue}
    $props = $adapter.GetIPProperties()
    foreach ($entry in $props.UnicastAddresses) {
        if ($entry.Address.AddressFamily -ne 'InterNetwork') {continue}
        foreach ($gw in $props.GatewayAddresses) {
            if ($gw.Address.AddressFamily -eq 'InterNetwork') {
                Write-Output "$($entry.Address)/$($entry.IPv4Mask) $($gw.Address)"
            }
        }
    }
}
"""


def wifi():
    output = subprocess.check_output(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', NETWORK])
    candidates = set()
    for line in output.decode('ascii').splitlines():
        local, gateway = line.split()
        nic, phone = IPv4Interface(local), IPv4Address(gateway)
        if nic.ip.is_private and not nic.ip.is_link_local and phone in nic.network and nic.ip != phone:
            candidates.add((str(nic.ip), str(phone)))
    if len(candidates) != 1:
        raise SystemExit('未识别到唯一的无线网络，请让电脑连接手机热点后重试。')
    return candidates.pop()


def demo_app(host, phone, folder):
    folder.mkdir(parents=True, exist_ok=True)
    os.environ['HEALTH_DB_PATH'] = str(folder / 'health.sqlite3')
    os.environ['ECG_UPLOAD_DIR'] = str(folder / 'uploads')
    from desktop_launcher import create_app
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    from starlette.responses import PlainTextResponse
    app = TrustedHostMiddleware(create_app(), allowed_hosts=[host])

    async def restricted(scope, receive, send):
        if scope['type'] in ('http', 'websocket') and (scope.get('client') or ('',))[0] not in {host, phone}:
            if scope['type'] == 'websocket':
                await send({'type': 'websocket.close', 'code': 1008})
            else:
                await PlainTextResponse('Hotspot only', status_code=403)(scope, receive, send)
            return
        await app(scope, receive, send)
    return restricted


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    host, phone = wifi()
    print(f'手机热点网关 {phone}，电脑和手机浏览器均打开 http://{host}:8010', flush=True)
    if not args.check:
        import uvicorn
        print('仅在个人热点上使用。HTTP 未加密，请使用演示账号和模拟数据。按 Ctrl+C 停止。', flush=True)
        uvicorn.run(demo_app(host, phone, ROOT / 'runtime' / 'hotspot-demo'),
                    host=host, port=8010, proxy_headers=False)
