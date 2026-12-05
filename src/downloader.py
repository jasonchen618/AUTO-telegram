from __future__ import annotations

import re
import shutil
from pathlib import Path

from engine import Cancelled, Runner
from model import Settings, runtime_binary

ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
URL_RE = re.compile(r'^(?:https?://)?t\.me/(?:c/\d+/\d+|[^/]+/\d+)(?:\?.*)?$', re.I)


def parse_links(text: str) -> list[str]:
    result = []
    for raw in text.splitlines():
        value = raw.strip()
        if value and URL_RE.match(value) and value not in result:
            result.append(value if value.startswith('http') else 'https://' + value)
    return result


def sanitize_filename(value: str, fallback: str = 'telegram') -> str:
    value = ILLEGAL.sub('_', value or '').strip().rstrip(' .')
    value = re.sub(r'\s+', ' ', value)
    if not value or value.upper() in {'CON', 'PRN', 'AUX', 'NUL'} or re.fullmatch(r'COM[1-9]|LPT[1-9]', value.upper()):
        value = fallback
    return value[:180].rstrip(' .') or fallback


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(2, 10000):
        candidate = path.with_name(f'{path.stem} ({index}){path.suffix}')
        if not candidate.exists():
            return candidate
    raise ValueError(f'保存目录中同名文件过多：{path.name}')


def rename_downloads(directory: Path, emit, links: list[str]):
    count = 0
    for item in sorted(directory.iterdir()):
        if not item.is_file() or '__' not in item.name:
            continue
        _, caption, original = item.name.split('__', 2)
        suffix = Path(original).suffix or item.suffix
        stem = sanitize_filename(caption, sanitize_filename(Path(original).stem, 'telegram'))
        target = unique_path(directory / (stem + suffix))
        item.rename(target)
        count += 1
        emit('log', f'已保存：{target.name}')
    return count


class Downloader(Runner):
    def run_download(self, settings: Settings, links: list[str], destination: Path):
        if not links:
            raise ValueError('请至少输入一个有效的 Telegram 消息链接。')
        if not destination.exists() or not destination.is_dir():
            raise ValueError('下载目录不存在，请重新选择。')
        binary = runtime_binary(self.base, 'tdl.exe')
        if not binary.exists():
            raise ValueError('缺少 tdl.exe，请使用完整 EXE 或将 tdl.exe 放入 bin。')
        destination = destination.resolve()
        session = self.base / 'logs' / 'downloads'
        session.mkdir(parents=True, exist_ok=True)
        logfile = session / f'{__import__("time").strftime("%Y%m%d-%H%M%S")}.log'
        args = settings.common(self.base) + ['download', '--dir', str(destination), '--template',
            '{{ .MessageID }}__{{ filenamify .FileCaption }}__{{ filenamify .FileName }}']
        for link in links:
            args += ['--url', link]
        self.emit('status', f'正在下载 {len(links)} 条 Telegram 链接…')
        rc = self.command(args, logfile)
        if rc:
            raise ValueError(f'tdl 下载失败（退出码 {rc}）。\n{self.tail(logfile)}')
        count = rename_downloads(destination, self.emit, links)
        self.emit('finished_download', {'count': count, 'directory': str(destination)})

