"""自动探测本机代理，让软件无需开启 TUN 模式即可直连 Telegram。

探测优先级：
  1. Windows 系统代理（注册表 Internet Settings，ProxyServer）
  2. 常见代理软件配置文件（Clash Verge / Meta / for Windows、v2rayN、sing-box、mihomo）
  3. 常见本地端口扫描（7890/10808/10809/1080/2080/...）
  4. 环境变量 HTTP_PROXY / HTTPS_PROXY / ALL_PROXY

每个候选都做真实的 socks5/http CONNECT 握手验证，只有能连通
api.telegram.org 的才返回。全程无 TUN、无需改系统设置。
"""
from __future__ import annotations

import os
import re
import socket
import struct
import sys
import winreg
from pathlib import Path

CANDIDATE_PORTS = [
    7890, 7891, 7892, 7897, 10808, 10809, 1080, 1086, 1087,
    2080, 2081, 7078, 8888, 8889, 10800, 10801, 20800, 33210,
]
PROBE_HOST = 'api.telegram.org'
PROBE_PORT = 443
TIMEOUT = 2.0


def log(msg: str):
    print(msg, flush=True)


def _reg_system_proxy() -> list[str]:
    results = []
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r'Software\Microsoft\Windows\CurrentVersion\Internet Settings')
        try:
            enable, _ = winreg.QueryValueEx(key, 'ProxyEnable')
            server, _ = winreg.QueryValueEx(key, 'ProxyServer')
            if enable and server:
                results.append(str(server))
        finally:
            winreg.CloseKey(key)
    except Exception:
        pass
    return results


def _config_files() -> list[str]:
    """从常见代理软件配置里提取 mixed-port / port / socks-port。"""
    appdata = Path(os.environ.get('APPDATA', ''))
    home = Path(os.environ.get('USERPROFILE', ''))
    local = Path(os.environ.get('LOCALAPPDATA', ''))
    files = [
        appdata / 'clash-verge' / 'clash-verge.yaml',
        appdata / 'io.github.clash-verge-rev' / 'clash-verge.yaml',
        appdata / 'Clash for Windows' / 'config.yaml',
        appdata / 'Clash' / 'config.yaml',
        appdata / 'mihomo' / 'config.yaml',
        appdata / 'sing-box' / 'config.json',
        appdata / 'v2rayN' / 'guiConfigs' / 'config.json',
        appdata / 'NekoRay' / 'nekoray' / 'groups.json',
        home / '.clash' / 'config.yaml',
        home / '.config' / 'mihomo' / 'config.yaml',
        local / 'Clash for Windows' / 'config.yaml',
    ]
    results = []
    port_re = re.compile(r'(?:mixed-port|mixed_port|socks-port|socks_port|port|http-port|http_port)\s*[:=]\s*"?(\d{2,5})', re.I)
    for f in files:
        if not f.exists():
            continue
        try:
            text = f.read_text(encoding='utf-8', errors='ignore')
            for m in port_re.finditer(text):
                p = int(m.group(1))
                if 1024 <= p <= 65535:
                    results.append(f'127.0.0.1:{p}')
        except Exception:
            pass
    return results


def _env_proxy() -> list[str]:
    results = []
    for name in ('HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy', 'HTTP_PROXY', 'http_proxy'):
        value = os.environ.get(name)
        if value:
            results.append(value)
    return results


def _port_scan() -> list[str]:
    return [f'127.0.0.1:{p}' for p in CANDIDATE_PORTS]


def normalize(addr: str) -> tuple[str, str] | None:
    addr = addr.strip()
    if not addr:
        return None
    if '://' not in addr:
        addr = 'http://' + addr
    m = re.match(r'^(https?|socks5|socks5h)://([^/:]+):(\d+)', addr, re.I)
    if not m:
        return None
    scheme = m.group(1).lower()
    kind = 'socks5' if scheme.startswith('socks') else 'http'
    return kind, f'{m.group(2)}:{m.group(3)}'


def _socks5_handshake(host: str, port: str) -> bool:
    """完整 socks5 握手：greeting -> auth -> CONNECT，成功后读 reply。"""
    try:
        h, p = host, int(port)
        s = socket.create_connection((h, p), timeout=TIMEOUT)
        try:
            s.sendall(b'\x05\x01\x00')
            head = s.recv(2)
            if len(head) < 2 or head[0] != 5:
                return False
            if head[1] == 0:
                pass
            elif head[1] == 2:
                s.sendall(b'\x02\x01\x00')
                if s.recv(2) != b'\x02\x00':
                    return False
            else:
                return False
            target = PROBE_HOST.encode()
            req = b'\x05\x01\x00\x03' + bytes([len(target)]) + target + struct.pack('!H', PROBE_PORT)
            s.sendall(req)
            reply = s.recv(4)
            if len(reply) < 4 or reply[1] != 0:
                return False
            atyp = reply[3]
            if atyp == 1:
                s.recv(4)
            elif atyp == 3:
                ln = s.recv(1)
                s.recv(ln[0])
            elif atyp == 4:
                s.recv(16)
            else:
                return False
            s.recv(2)
            return True
        finally:
            s.close()
    except Exception:
        return False


def _http_connect(host: str, port: str) -> bool:
    try:
        s = socket.create_connection((host, int(port)), timeout=TIMEOUT)
        try:
            req = (f'CONNECT {PROBE_HOST}:{PROBE_PORT} HTTP/1.1\r\n'
                   f'Host: {PROBE_HOST}:{PROBE_PORT}\r\n\r\n').encode()
            s.sendall(req)
            data = s.recv(64)
            return data.startswith(b'HTTP/1.1 2') or data.startswith(b'HTTP/1.0 2')
        finally:
            s.close()
    except Exception:
        return False


def verify(kind: str, hostport: str) -> bool:
    host, port = hostport.rsplit(':', 1)
    if kind == 'socks5':
        return _socks5_handshake(host, port)
    return _http_connect(host, port)


def detect(verbose: bool = False) -> tuple[str, str] | None:
    """返回 (proxy_url, 来源描述)，找不到返回 None。"""
    sources = [
        ('系统代理', _reg_system_proxy()),
        ('代理软件配置', _config_files()),
        ('环境变量', _env_proxy()),
        ('本地端口扫描', _port_scan()),
    ]
    seen = set()
    for name, candidates in sources:
        for raw in candidates:
            parsed = normalize(raw)
            if not parsed:
                continue
            kind, hp = parsed
            # 同一地址两种协议都试；mixed 端口两者都通时优先 socks5。
            kinds = ['socks5', 'http'] if kind == 'socks5' else ['http', 'socks5']
            for probe_kind in kinds:
                key = (probe_kind, hp)
                if key in seen:
                    continue
                seen.add(key)
                if verbose:
                    log(f'  探测 [{name}] {probe_kind}://{hp} ...')
                if verify(probe_kind, hp):
                    url = f'{probe_kind}://{hp}'
                    return url, name
    return None


def main():
    verbose = '-v' in sys.argv
    log('正在自动探测本机代理（无需 TUN 模式）…')
    result = detect(verbose)
    if not result:
        log('NOT_FOUND')
        log('未发现可用代理。请确认代理软件已开启“系统代理”或其本地端口处于监听状态。')
        return 1
    url, source = result
    log(f'FOUND {url}  (来源：{source})')
    log('该代理可直接用于 Telegram 登录、上传与下载，无需开启 TUN 模式。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
