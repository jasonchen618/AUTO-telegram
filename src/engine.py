from __future__ import annotations
import html
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from PIL import Image, ImageOps
from model import BASE, Ledger, Settings, batches, delete_confirmed, make_tag, normalize_chat, runtime_binary, validate_caption, within

MAX_SIZE = 1_900_000_000
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

def runtime_env(base: Path):
    env = os.environ.copy()
    # tdl's own logger uses os.UserHomeDir even when --storage is explicit.
    # Isolate that child process without changing the user's Windows environment.
    env['USERPROFILE'] = str(base / 'tdl_home')
    env['TEMP'] = env['TMP'] = str(base / 'work' / 'temp')
    (base / 'tdl_home').mkdir(parents=True, exist_ok=True)
    (base / 'work' / 'temp').mkdir(parents=True, exist_ok=True)
    return env

class Cancelled(Exception):
    pass

class Runner:
    def __init__(self, base: Path = BASE, emit=None):
        self.base = base
        self.emit = emit or (lambda kind, value: None)
        self.cancel = threading.Event()
        self.process = None
        self.session = None

    def stop(self):
        self.cancel.set()

    def check(self):
        if self.cancel.is_set():
            raise Cancelled('任务已停止；未确认的批次请先到频道核对。')

    def log(self, text):
        self.emit('log', text)
        if self.session:
            with (self.session / 'events.log').open('a', encoding='utf-8') as out:
                out.write(time.strftime('%H:%M:%S ') + text + '\n')

    def command(self, args, logfile: Path):
        self.check()
        logfile.parent.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        with logfile.open('wb') as out:
            self.process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                            cwd=str(self.base), creationflags=NO_WINDOW, env=runtime_env(self.base))
            try:
                while self.process.poll() is None:
                    if self.cancel.wait(0.3):
                        self.process.terminate()
                        self.process.wait(timeout=15)
                        raise Cancelled('已停止；正在发送的批次结果可能需要核对。')
                    self.emit('heartbeat', int(time.monotonic() - started))
                return self.process.returncode
            finally:
                if self.process.poll() is None:
                    self.process.kill()
                    self.process.wait()
                self.process = None

    @staticmethod
    def tail(path):
        with path.open('rb') as stream:
            stream.seek(max(0, path.stat().st_size - 6000))
            return re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', stream.read().decode('utf-8', 'replace'))[-2500:]

    def prepare(self, media, dest: Path, settings: Settings, index: int):
        self.check()
        if not media.unchanged():
            raise ValueError(f'文件已变化，请重新扫描：{media.path.name}')
        if media.kind == '图片':
            target = dest / f'{index:02d}.jpg'
            with Image.open(media.path) as image:
                image.seek(0)
                image = ImageOps.exif_transpose(image)
                if image.width / image.height > 20 or image.height / image.width > 20:
                    raise ValueError(f'图片长宽比例超过 Telegram 限制：{media.path.name}')
                image.thumbnail((2560, 2560), Image.Resampling.LANCZOS)
                if image.mode in ('RGBA', 'LA') or 'transparency' in image.info:
                    rgba = image.convert('RGBA')
                    result = Image.new('RGB', rgba.size, 'white')
                    result.paste(rgba, mask=rgba.getchannel('A'))
                else:
                    result = image.convert('RGB')
                result.save(target, 'JPEG', quality=92, optimize=True)
        else:
            # Probe output stays on disk so stdout pipes cannot deadlock during cancellation.
            probe_log = dest / f'{index:02d}-probe.json'
            probe = [str(runtime_binary(self.base, 'ffprobe.exe')), '-v', 'error', '-show_streams', '-show_format',
                     '-of', 'json', str(media.path)]
            if self.command(probe, probe_log):
                raise ValueError(f'视频无法读取：{media.path.name}\n{self.tail(probe_log)}')
            info = json.loads(probe_log.read_text(encoding='utf-8'))
            video = next((v for v in info['streams'] if v.get('codec_type') == 'video'
                          and not v.get('disposition', {}).get('attached_pic')), None)
            audio = next((v for v in info['streams'] if v.get('codec_type') == 'audio'), None)
            if not video:
                raise ValueError(f'没有可用视频轨道：{media.path.name}')
            compatible = video.get('codec_name') == 'h264' and video.get('pix_fmt') == 'yuv420p' and (
                not audio or audio.get('codec_name') == 'aac')
            if not compatible and not settings.convert:
                raise ValueError(f'{media.path.name} 需要转换；请勾选“允许转换不兼容视频”后重试。')
            if compatible and media.size > MAX_SIZE:
                raise ValueError(f'{media.path.name} 超过 1.9 GB，请先分段或压缩。')
            target = dest / f'{index:02d}.mp4'
            args = [str(runtime_binary(self.base, 'ffmpeg.exe')), '-hide_banner', '-loglevel', 'error', '-nostdin',
                    '-y', '-i', str(media.path), '-map', f'0:{video["index"]}']
            if audio:
                args += ['-map', f'0:{audio["index"]}']
            if compatible:
                self.log(f'重封装视频：{media.path.name}')
                args += ['-c', 'copy']
            else:
                self.log(f'转换 H.264/AAC 视频：{media.path.name}（长视频可能需要较长时间）')
                args += ['-vf', 'scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1', '-c:v', 'libx264',
                         '-preset', 'fast', '-crf', '22', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '160k']
            args += ['-map_metadata', '-1', '-movflags', '+faststart', str(target)]
            video_log = dest / f'{index:02d}-ffmpeg.log'
            if self.command(args, video_log):
                raise ValueError(f'视频转换失败：{media.path.name}\n{self.tail(video_log)}')
        if not media.unchanged():
            raise ValueError(f'处理期间源文件变化，未发送：{media.path.name}')
        if not target.exists() or not 0 < target.stat().st_size <= MAX_SIZE:
            raise ValueError(f'处理后文件为空或超过 1.9 GB：{media.path.name}')
        return target

    def run(self, settings: Settings, files, captions):
        confirmed = deleted = skipped = 0
        try:
            settings.validate_account()
            normalize_chat(settings.chat)
            for caption in captions.values():
                validate_caption(caption)
            ledger = Ledger(self.base / 'history.json')
            files, done, uncertain = ledger.split(files, settings)
            skipped = len(done)
            if uncertain:
                raise ValueError(f'发现 {len(uncertain)} 个结果待核对的文件。请先到频道检查，然后在“上传记录”中解除选中记录。')
            if not files:
                self.log(f'没有待发送文件；跳过已确认成功的 {skipped} 个文件。')
                return
            for name in ('tdl.exe', 'ffmpeg.exe', 'ffprobe.exe'):
                if not runtime_binary(self.base, name).exists():
                    raise ValueError(f'缺少运行依赖 {name}；请重新下载完整 EXE 或按源码说明准备 bin。')
            session_id = time.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8]
            self.session = self.base / 'logs' / session_id
            self.session.mkdir(parents=True)
            self.log(f'开始：{len(files)} 个媒体；跳过 {skipped} 个已确认成功的文件。')
            groups = list(batches(files))
            self.emit('progress', (0, len(files)))
            for number, (folder, members) in enumerate(groups, 1):
                self.check()
                caption = captions.get(str(folder), make_tag(folder.name))
                validate_caption(caption)
                self.log(f'相册 {number}/{len(groups)}：{folder.name}，{len(members)} 项，{caption}')
                work = self.base / 'work' / session_id / f'{number:05d}'
                work.mkdir(parents=True)
                if shutil.disk_usage(work).free < sum(m.size for m in members) + 256 * 1024**2:
                    raise ValueError('D 盘剩余空间不足以保存本批工作副本，请释放空间。')
                staged = []
                for index, media in enumerate(members, 1):
                    self.emit('status', f'准备相册 {number}/{len(groups)} · {index}/{len(members)} · {media.path.name}')
                    staged.append(self.prepare(media, work, settings, index))
                self.check()
                if any(not media.unchanged() for media in members):
                    raise ValueError('发送前检测到源文件变化，请重新扫描。')
                caption_file = work / 'caption.expr'
                caption_file.write_text(json.dumps(html.escape(caption, quote=False), ensure_ascii=False), encoding='utf-8')
                args = settings.common(self.base) + ['upload', '--group', '--photo', '--rm', '--chat',
                    normalize_chat(settings.chat), '--caption', str(caption_file), '--limit', '1', '--threads', '4',
                    '--disable-progress-ps']
                for target in staged:
                    args += ['--path', str(target)]
                upload_log = self.session / f'{number:05d}-tdl.log'
                ledger.put(members, settings, 'pending', work=str(work), log=str(upload_log))
                self.emit('status', f'正在发送相册 {number}/{len(groups)} · 等待 Telegram 确认')
                try:
                    rc = self.command(args, upload_log)
                except Exception:
                    ledger.put(members, settings, 'uncertain', work=str(work), log=str(upload_log))
                    raise
                if any(target.exists() for target in staged):
                    ledger.put(members, settings, 'uncertain', work=str(work), log=str(upload_log))
                    raise ValueError(f'本批尚未确认全部发送成功（tdl 退出码 {rc}）。源文件已保留。\n'
                                     f'请核对频道与上传记录；日志：{upload_log}\n{self.tail(upload_log)}')
                ledger.put(members, settings, 'confirmed', work=str(work), log=str(upload_log))
                confirmed += len(members)
                if settings.delete:
                    for media in members:
                        try:
                            delete_confirmed(media, Path(settings.source).resolve(), self.base)
                            deleted += 1
                            self.log(f'已删除成功上传的源文件：{media.path.name}')
                        except (OSError, ValueError) as error:
                            self.log(f'保留源文件：{error}')
                self.log(f'相册已确认发送成功；累计 {confirmed} 项。')
                self.emit('progress', (confirmed, len(files)))
                # The only recursive deletion is a validated, unique per-batch work directory.
                if not within(work, self.base / 'work') or work == self.base / 'work':
                    raise ValueError('临时目录边界检查失败。')
                shutil.rmtree(work)
            self.log('本次上传完成。')
        except Cancelled as error:
            self.emit('cancelled', str(error))
            self.log(str(error))
        except Exception as error:
            self.emit('error', str(error))
            self.log(str(error))
        finally:
            self.emit('finished', dict(confirmed=confirmed, deleted=deleted, skipped=skipped))
