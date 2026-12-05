from __future__ import annotations
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path

BASE = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[1]
RESOURCE_BASE = Path(getattr(sys, '_MEIPASS', BASE))
IMAGES = {'.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tif', '.tiff', '.gif'}
VIDEOS = {'.mp4', '.m4v', '.mov', '.mkv', '.avi', '.webm', '.flv', '.wmv', '.ts', '.mts', '.m2ts'}

def runtime_binary(base: Path, name: str) -> Path:
    root = RESOURCE_BASE if getattr(sys, 'frozen', False) else base
    return root / 'bin' / name

def atomic_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    with tmp.open('w', encoding='utf-8') as out:
        json.dump(obj, out, ensure_ascii=False, indent=2)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)

def within(path: Path, parent: Path) -> bool:
    return path.resolve().is_relative_to(parent.resolve())

def linked(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())

def normalize_chat(value: str) -> str:
    value = value.strip()
    if value.startswith(('https://t.me/', 'http://t.me/', 't.me/')):
        value = '@' + value.rstrip('/').split('/')[-1]
    if value.startswith('-100') and value[4:].isdigit():
        value = value[4:]
    if re.fullmatch(r'[1-9]\d*', value) or re.fullmatch(r'@[A-Za-z][A-Za-z0-9_]{3,}', value):
        return value
    raise ValueError('请填写频道 ID（例如 -1001234567890）或 @频道用户名；不支持邀请链接。')

def make_tag(name: str) -> str:
    name = re.sub(r'[^\w\u4e00-\u9fff]+', '_', name, flags=re.UNICODE).strip('_')
    if not name:
        name = '相册'
    if name.isdigit():
        name = '相册_' + name
    return '#' + name[:100]

def validate_caption(caption: str):
    if len(caption.encode('utf-16-le')) // 2 > 1024:
        raise ValueError('相册说明不能超过 1024 个字符（表情可能占两个字符）。')

@dataclass
class Settings:
    namespace: str = 'album-helper'
    proxy: str = ''
    source: str = ''
    chat: str = ''
    recursive: bool = True
    mode: str = '图片和视频'
    delete: bool = False
    convert: bool = True
    auto_proxy: bool = True

    @classmethod
    def load(cls, base: Path = BASE):
        path = base / 'config.json'
        if not path.exists():
            return cls()
        raw = json.loads(path.read_text(encoding='utf-8'))
        allowed = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in raw.items() if k in allowed})

    def save(self, base: Path = BASE):
        atomic_json(base / 'config.json', asdict(self))

    def validate_account(self):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', self.namespace):
            raise ValueError('账号名称请使用 1–40 位英文字母、数字、下划线或连字符。')
        if self.proxy and not self.proxy.startswith(('socks5://', 'http://', 'https://')):
            raise ValueError('代理请使用 socks5:// 或 http:// 格式。')

    def effective_proxy(self):
        """返回实际使用的代理：手动优先；否则自动探测本机代理，无需 TUN。"""
        if self.proxy.strip():
            return self.proxy.strip(), '手动指定'
        if not self.auto_proxy:
            return '', '直连'
        try:
            from proxy_detect import detect
            found = detect()
        except Exception:
            found = None
        if found:
            return found[0], f'自动探测（{found[1]}）'
        return '', '未发现代理（直连）'

    def common(self, base: Path = BASE) -> list[str]:
        self.validate_account()
        args = [str(runtime_binary(base, 'tdl.exe')), '--storage', f'type=bolt,path={base / "data"}',
                '--ns', self.namespace, '--reconnect-timeout', '1m']
        proxy, _ = self.effective_proxy()
        if proxy:
            args += ['--proxy', proxy]
        return args

@dataclass(frozen=True)
class MediaFile:
    path: Path
    size: int
    mtime: int
    device: int
    inode: int
    kind: str

    @classmethod
    def read(cls, path: Path):
        stat = path.stat()
        return cls(path.resolve(), stat.st_size, stat.st_mtime_ns, stat.st_dev, stat.st_ino,
                   '图片' if path.suffix.lower() in IMAGES else '视频')

    def unchanged(self) -> bool:
        try:
            stat = self.path.stat()
            return not self.path.is_symlink() and (stat.st_size, stat.st_mtime_ns, stat.st_dev, stat.st_ino) == (
                self.size, self.mtime, self.device, self.inode)
        except OSError:
            return False

    def key(self, settings: Settings):
        text = json.dumps([settings.namespace, normalize_chat(settings.chat), str(self.path).casefold(),
                           self.size, self.mtime, self.device, self.inode], ensure_ascii=False)
        return hashlib.sha256(text.encode('utf-8')).hexdigest()

def scan(settings: Settings, base: Path = BASE):
    if not settings.source.strip():
        raise ValueError('请先选择上传文件夹。')
    source = Path(settings.source)
    if linked(source):
        raise ValueError('请选择实际媒体目录，不要选择符号链接或目录联接。')
    source = source.resolve()
    if not source.is_dir():
        raise ValueError('上传文件夹不存在。')
    if within(source, base):
        raise ValueError('请选择软件目录以外的媒体文件夹。')
    allowed = IMAGES | VIDEOS
    if settings.mode == '仅图片':
        allowed = IMAGES
    elif settings.mode == '仅视频':
        allowed = VIDEOS
    results, skipped = [], 0
    def fail(error):
        raise error
    for root, dirs, names in os.walk(source, followlinks=False, onerror=fail):
        parent = Path(root)
        dirs[:] = sorted([name for name in dirs if not linked(parent / name)
                          and not within(parent / name, base)], key=str.casefold) if settings.recursive else []
        for name in sorted(names, key=str.casefold):
            path = parent / name
            if path.is_symlink() or within(path, base) or path.suffix.lower() not in allowed:
                skipped += 1
                continue
            media = MediaFile.read(path)
            if media.size == 0:
                skipped += 1
            else:
                results.append(media)
    return results, skipped

def batches(files: list[MediaFile]):
    groups = {}
    for media in files:
        groups.setdefault(media.path.parent, []).append(media)
    for folder, members in groups.items():
        for i in range(0, len(members), 10):
            yield folder, members[i:i + 10]

class Ledger:
    def __init__(self, path: Path):
        self.path = path
        self.records = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        if not isinstance(self.records, dict):
            raise ValueError('上传记录格式错误；请保留文件并检查，不要直接删除后重试。')

    def save(self):
        atomic_json(self.path, self.records)

    def put(self, files: list[MediaFile], settings: Settings, status: str, **details):
        import datetime
        for media in files:
            self.records[media.key(settings)] = dict(path=str(media.path), chat=normalize_chat(settings.chat),
                account=settings.namespace, status=status, time=datetime.datetime.now().isoformat(timespec='seconds'), **details)
        self.save()

    def split(self, files: list[MediaFile], settings: Settings):
        ready, done, uncertain = [], [], []
        for media in files:
            status = self.records.get(media.key(settings), {}).get('status')
            (done if status == 'confirmed' else uncertain if status else ready).append(media)
        return ready, done, uncertain

def delete_confirmed(media: MediaFile, source: Path, base: Path):
    if not within(media.path, source) or within(media.path, base) or not media.unchanged():
        raise ValueError(f'源文件发生变化或路径不符合删除条件，已保留：{media.path}')
    media.path.unlink()
