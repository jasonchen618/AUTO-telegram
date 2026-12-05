from __future__ import annotations
import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText
from engine import Cancelled, Runner, runtime_env
from downloader import Downloader, parse_links
from model import BASE, Ledger, Settings, atomic_json, batches, make_tag, normalize_chat, scan, validate_caption

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title('TDL 相册助手 · 图片与视频')
        self.geometry('1040x1000')
        self.minsize(900, 900)
        self.configure(bg='#eef2f7')
        self.events = queue.Queue()
        self.runner = None
        self.busy = False
        self.download_dir = tk.StringVar(value=str(Path.home() / 'Downloads'))
        self.files = []
        self.controls = []
        self.folder_ids = {}
        self.channels = {}
        self.last_status = '选择文件夹，登录账号，然后开始上传。'
        try:
            self.settings = Settings.load()
            self.captions = json.loads((BASE / 'tags.json').read_text(encoding='utf-8')) if (BASE / 'tags.json').exists() else {}
        except Exception as error:
            self.settings, self.captions = Settings(), {}
            messagebox.showwarning('配置读取失败', f'本次使用默认设置。原配置文件保留。\n{error}', parent=self)
        self.vars = {name: (tk.BooleanVar(value=value) if isinstance(value, bool) else tk.StringVar(value=value))
                     for name, value in vars(self.settings).items()}
        self.status = tk.StringVar(value=self.last_status)
        self.summary = tk.StringVar(value='尚未扫描媒体')
        self.account = tk.StringVar(value='尚未检查登录状态')
        self.login_mode = tk.StringVar(value='扫码登录')
        self._style()
        self._layout()
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.after(120, self.poll)

    def _style(self):
        style = ttk.Style(self)
        style.theme_use('clam')
        style.configure('.', font=('Microsoft YaHei UI', 10), background='#eef2f7', foreground='#172c44')
        style.configure('TFrame', background='#eef2f7')
        style.configure('TLabelframe', background='#eef2f7', bordercolor='#cfdae6')
        style.configure('TLabelframe.Label', font=('Microsoft YaHei UI', 10, 'bold'))
        style.configure('TButton', padding=(12, 7))
        style.configure('Accent.TButton', background='#147eb8', foreground='white', font=('Microsoft YaHei UI', 11, 'bold'))
        style.map('Accent.TButton', background=[('active', '#116c9e'), ('disabled', '#a9bac7')])
        style.configure('TEntry', padding=5, fieldbackground='white')
        style.configure('Treeview', rowheight=29, fieldbackground='white', background='white')
        style.configure('Treeview.Heading', font=('Microsoft YaHei UI', 10, 'bold'), padding=6)

    def button(self, parent, text, command, **kwargs):
        result = ttk.Button(parent, text=text, command=command, **kwargs)
        self.controls.append((result, 'normal'))
        return result

    def entry(self, parent, name, **kwargs):
        result = ttk.Entry(parent, textvariable=self.vars[name], **kwargs)
        self.controls.append((result, 'normal'))
        return result

    def combo(self, parent, variable, values, **kwargs):
        result = ttk.Combobox(parent, textvariable=variable, values=values, state='readonly', **kwargs)
        self.controls.append((result, 'readonly'))
        return result

    def checkbutton(self, parent, name, text):
        result = ttk.Checkbutton(parent, text=text, variable=self.vars[name])
        self.controls.append((result, 'normal'))
        return result

    def _layout(self):
        shell = ttk.Frame(self, padding=20)
        shell.pack(fill='both', expand=True)
        title = ttk.Frame(shell)
        title.pack(fill='x', pady=(0, 12))
        ttk.Label(title, text='TDL 相册助手', font=('Microsoft YaHei UI', 23, 'bold')).pack(side='left')
        ttk.Label(title, text='图片 · 视频 · 混合相册', foreground='#587186').pack(side='left', padx=18, pady=(10, 0))
        account = ttk.LabelFrame(shell, text=' 1  账号与连接 ', padding=12)
        account.pack(fill='x', pady=(0, 10))
        account.columnconfigure(3, weight=1)
        ttk.Label(account, text='账号名称').grid(row=0, column=0, sticky='w')
        self.entry(account, 'namespace', width=20).grid(row=0, column=1, padx=(8, 18), sticky='w')
        ttk.Label(account, text='代理地址').grid(row=0, column=2, sticky='w')
        self.entry(account, 'proxy').grid(row=0, column=3, padx=8, sticky='ew')
        self.button(account, '检测代理', self.detect_proxy).grid(row=0, column=4, padx=(4, 8))
        loginrow = ttk.Frame(account)
        loginrow.grid(row=1, column=0, columnspan=5, sticky='ew', pady=(10, 0))
        self.combo(loginrow, self.login_mode, ['扫码登录', '手机号验证码'], width=24).pack(side='left')
        self.button(loginrow, '登录账号', self.login).pack(side='left', padx=8)
        self.button(loginrow, '检查登录 / 读取频道', self.load_channels).pack(side='left')
        ttk.Label(loginrow, textvariable=self.account, foreground='#587186').pack(side='left', padx=12)
        autoproxy = ttk.Frame(account)
        autoproxy.grid(row=2, column=0, columnspan=5, sticky='w', pady=(7, 0))
        self.checkbutton(autoproxy, 'auto_proxy', '自动探测本机代理（无需 TUN 模式）').pack(side='left')
        ttk.Label(autoproxy, text='代理地址留空即自动检测；二维码、验证码和两步密码都在软件窗口内完成，不再弹出 CMD。',
                  foreground='#6a7d8e', font=('Microsoft YaHei UI', 9)).pack(side='left', padx=10)

        send = ttk.LabelFrame(shell, text=' 2  上传设置 ', padding=12)
        send.pack(fill='x', pady=(0, 10))
        send.columnconfigure(1, weight=1)
        ttk.Label(send, text='媒体文件夹').grid(row=0, column=0, sticky='w')
        self.entry(send, 'source').grid(row=0, column=1, padx=10, sticky='ew')
        self.button(send, '选择文件夹', self.browse).grid(row=0, column=2)
        self.button(send, '扫描预览', self.scan_files).grid(row=0, column=3, padx=(8, 0))
        ttk.Label(send, text='目标频道').grid(row=1, column=0, sticky='w', pady=(8, 0))
        self.entry(send, 'chat').grid(row=1, column=1, padx=10, sticky='ew', pady=(8, 0))
        self.channel_pick = self.combo(send, tk.StringVar(), [], width=34)
        self.channel_pick.grid(row=1, column=2, columnspan=2, sticky='ew', pady=(8, 0))
        self.channel_pick.bind('<<ComboboxSelected>>', self.select_channel)
        opts = ttk.Frame(send)
        opts.grid(row=2, column=0, columnspan=4, sticky='ew', pady=(10, 0))
        self.combo(opts, self.vars['mode'], ['图片和视频', '仅图片', '仅视频'], width=15).pack(side='left')
        self.checkbutton(opts, 'recursive', '包含子文件夹').pack(side='left', padx=14)
        self.checkbutton(opts, 'convert', '允许转换不兼容视频').pack(side='left')
        self.checkbutton(opts, 'delete', '成功后删除源文件').pack(side='left', padx=14)

        # Reserve the footer before the expanding preview, including on 125% DPI displays.
        footer = ttk.Frame(shell)
        footer.pack(side='bottom', fill='x')
        preview = ttk.LabelFrame(shell, text=' 3  相册预览与标签 ', padding=10)
        preview.pack(fill='both', expand=True, pady=(0, 10))
        toolbar = ttk.Frame(preview)
        toolbar.pack(fill='x', pady=(0, 6))
        ttk.Label(toolbar, textvariable=self.summary).pack(side='left')
        self.button(toolbar, '编辑选中文件夹标签', self.edit_tag).pack(side='right')
        columns = ('folder', 'photos', 'videos', 'albums', 'tag')
        frame = ttk.Frame(preview)
        frame.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(frame, columns=columns, show='headings', height=3, selectmode='browse')
        for col, text, width in [('folder', '文件夹', 280), ('photos', '图片', 55), ('videos', '视频', 55),
                                 ('albums', '消息批次', 80), ('tag', '标签 / 说明（双击编辑）', 310)]:
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, minwidth=45, stretch=col in ('folder', 'tag'))
        scroll = ttk.Scrollbar(frame, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')
        self.tree.bind('<Double-1>', lambda event: self.edit_tag())
        ttk.Label(preview, text='按文件夹分组，每条相册最多 10 项；单项发为单条媒体。视频规范化为 MP4，图片按照片发送。',
                  foreground='#6a7d8e', font=('Microsoft YaHei UI', 9)).pack(anchor='w', pady=(6, 0))

        download = ttk.LabelFrame(shell, text=' 4  Telegram 链接下载 ', padding=10)
        download.pack(fill='x', pady=(0, 10))
        download.columnconfigure(1, weight=1)
        ttk.Label(download, text='消息链接（每行一个）').grid(row=0, column=0, sticky='nw')
        self.download_links = ScrolledText(download, height=3, wrap='word')
        self.download_links.grid(row=0, column=1, columnspan=2, padx=10, sticky='ew')
        ttk.Label(download, text='保存目录').grid(row=1, column=0, sticky='w')
        ttk.Entry(download, textvariable=self.download_dir).grid(row=1, column=1, padx=10, sticky='ew')
        self.button(download, '选择目录', self.browse_download).grid(row=1, column=2)
        self.button(download, '开始下载', self.start_download, style='Accent.TButton').grid(row=2, column=1, sticky='w', padx=10, pady=6)

        actions = ttk.Frame(footer)
        actions.pack(fill='x', pady=(0, 8))
        self.button(actions, '开始上传', self.start_upload, style='Accent.TButton').pack(side='left')
        self.stop_button = ttk.Button(actions, text='停止任务', command=self.stop, state='disabled')
        self.stop_button.pack(side='left', padx=8)
        self.button(actions, '上传记录', self.history).pack(side='left')
        self.button(actions, '保存设置', self.save).pack(side='left', padx=8)
        self.button(actions, '打开日志', lambda: self.open_folder('logs')).pack(side='right')
        ttk.Label(footer, textvariable=self.status, wraplength=960).pack(anchor='w', pady=(0, 6))
        self.progress = ttk.Progressbar(footer, mode='determinate')
        self.progress.pack(fill='x', pady=(0, 8))
        self.logbox = ScrolledText(footer, height=4, font=('Microsoft YaHei UI', 9), background='#172c44',
                                   foreground='#dce8f3', relief='flat', state='disabled', wrap='word')
        self.logbox.pack(fill='x')

    def current(self):
        return Settings(**{name: var.get().strip() if isinstance(var.get(), str) else var.get()
                           for name, var in self.vars.items()})

    def save(self):
        try:
            settings = self.current()
            settings.validate_account()
            settings.save()
            atomic_json(BASE / 'tags.json', self.captions)
            self.write_log('设置已保存。')
        except Exception as error:
            messagebox.showerror('保存失败', str(error), parent=self)

    def browse(self):
        path = filedialog.askdirectory(parent=self, title='选择自有图片 / 视频所在文件夹', mustexist=True)
        if path:
            self.vars['source'].set(path)
            self.scan_files()

    def browse_download(self):
        path = filedialog.askdirectory(parent=self, title='选择下载保存目录', mustexist=True)
        if path:
            self.download_dir.set(path)

    def detect_proxy(self):
        self.write_log('正在探测本机代理（无需 TUN 模式）…')
        self.status.set('正在探测本机代理…')
        def work(runner):
            import io
            import contextlib
            from proxy_detect import detect
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                found = detect(verbose=True)
            for line in buf.getvalue().splitlines():
                if line.strip():
                    self.events.put(('log', line.strip()))
            if found:
                self.events.put(('proxy_found', found))
            else:
                self.events.put(('proxy_none', None))
        self.dispatch(work)

    def start_download(self):
        settings = self.current()
        links = parse_links(self.download_links.get('1.0', 'end'))
        destination = Path(self.download_dir.get().strip()).expanduser()
        if not links or not destination.is_dir():
            messagebox.showerror('下载设置错误', '请输入有效链接并选择存在的保存目录。', parent=self)
            return
        self.set_busy(True)
        self.runner = Downloader(emit=lambda kind, value: self.events.put((kind, value)))
        def worker():
            try: self.runner.run_download(settings, links, destination)
            except Exception as error: self.events.put(('error', str(error)))
            finally: self.events.put(('idle', None))
        threading.Thread(target=worker, daemon=True).start()

    def set_busy(self, value):
        self.busy = value
        for widget, state in self.controls:
            widget.configure(state='disabled' if value else state)
        self.stop_button.configure(state='normal' if value else 'disabled')

    def dispatch(self, function):
        if self.busy:
            return
        self.set_busy(True)
        self.runner = Runner(emit=lambda kind, value: self.events.put((kind, value)))
        def target():
            try:
                function(self.runner)
            except Exception as error:
                self.events.put(('error', str(error)))
            finally:
                self.events.put(('idle', None))
        threading.Thread(target=target, daemon=True).start()

    def scan_files(self):
        settings = self.current()
        def work(runner):
            self.events.put(('status', '正在扫描文件夹…'))
            files, skipped = scan(settings)
            self.events.put(('scanned', (files, skipped)))
        self.dispatch(work)

    def show_files(self, files, skipped):
        self.files = files
        self.tree.delete(*self.tree.get_children())
        self.folder_ids = {}
        groups = {}
        for media in files:
            groups.setdefault(str(media.path.parent), []).append(media)
        for i, (folder, members) in enumerate(groups.items()):
            caption = self.captions.setdefault(folder, make_tag(Path(folder).name))
            photos = sum(m.kind == '图片' for m in members)
            iid = str(i)
            self.folder_ids[iid] = folder
            self.tree.insert('', 'end', iid=iid, values=(Path(folder).name, photos, len(members) - photos,
                                                       (len(members) + 9) // 10, caption.replace('\n', ' ')))
        photos = sum(m.kind == '图片' for m in files)
        size = sum(m.size for m in files) / 1024**3
        self.summary.set(f'{len(files)} 项 · {photos} 张图片 · {len(files)-photos} 个视频 · {size:.2f} GB · 忽略 {skipped} 项')
        self.write_log(f'扫描完成：{len(files)} 个媒体，{len(groups)} 个文件夹，忽略 {skipped} 项。')
        self.status.set('预览已更新。可以双击文件夹修改标签，或直接开始上传。')

    def edit_tag(self):
        if self.busy:
            return
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo('编辑标签', '请先选择一个文件夹。', parent=self)
            return
        folder = self.folder_ids[selected[0]]
        dialog = tk.Toplevel(self)
        dialog.title('编辑相册标签 / 说明')
        dialog.geometry('620x300')
        dialog.transient(self)
        dialog.grab_set()
        ttk.Label(dialog, text=folder, wraplength=580).pack(anchor='w', padx=16, pady=12)
        text = tk.Text(dialog, height=6, font=('Microsoft YaHei UI', 11), wrap='word')
        text.pack(fill='both', expand=True, padx=16)
        text.insert('1.0', self.captions[folder])
        def commit():
            caption = text.get('1.0', 'end-1c').strip()
            try:
                validate_caption(caption)
                self.captions[folder] = caption
                atomic_json(BASE / 'tags.json', self.captions)
                self.tree.set(selected[0], 'tag', caption.replace('\n', ' '))
                dialog.destroy()
            except Exception as error:
                messagebox.showerror('标签未保存', str(error), parent=dialog)
        ttk.Button(dialog, text='保存标签', command=commit).pack(pady=12)

    def start_upload(self):
        settings = self.current()
        try:
            settings.validate_account()
            normalize_chat(settings.chat)
            if not settings.source:
                raise ValueError('请选择媒体文件夹。')
            settings.save()
            atomic_json(BASE / 'tags.json', self.captions)
        except Exception as error:
            messagebox.showerror('请检查设置', str(error), parent=self)
            return
        captions = dict(self.captions)
        self.progress['value'] = 0
        self.write_log('已开始任务。勾选删除时，仅删除本次确认上传成功且未变化的源文件。')
        def work(runner):
            files, skipped = scan(settings)
            if not files:
                raise ValueError('没有找到符合筛选条件的图片或视频。')
            self.events.put(('scanned', (files, skipped)))
            runner.run(settings, files, captions)
        self.dispatch(work)

    def login(self):
        settings = self.current()
        try:
            settings.validate_account()
            settings.save()
        except Exception as error:
            messagebox.showerror('登录设置错误', str(error), parent=self)
            return
        mode = {'扫码登录': 'qr', '手机号验证码': 'code'}[self.login_mode.get()]
        self.write_log('正在打开软件内登录窗口：二维码与验证码都在此窗口完成，不再弹出 CMD。')
        (BASE / 'data').mkdir(exist_ok=True)

        # 进程内弹出登录窗口，开发与 onefile 打包均可用。
        from gui_login import LoginWindow
        win = LoginWindow(self, settings.namespace, settings.proxy, mode)
        self.wait_window(win)
        if getattr(win, 'result', False):
            self.account.set(f'账号 {settings.namespace} 已登录')
            self.write_log('登录成功，可读取频道或开始上传。')
        else:
            self.write_log('登录窗口已关闭，未确认成功。')

    def load_channels(self):
        settings = self.current()
        try:
            args = settings.common() + ['chat', 'ls', '--output', 'json']
        except Exception as error:
            messagebox.showerror('连接设置错误', str(error), parent=self)
            return
        def work(runner):
            self.events.put(('status', '正在检查登录并读取可访问频道…'))
            output = BASE / 'logs' / 'channels.log'
            if runner.command(args, output):
                raise ValueError('无法读取频道，请检查登录和代理。\n' + runner.tail(output))
            raw = output.read_text(encoding='utf-8', errors='replace')
            decoder = json.JSONDecoder()
            channels = None
            for i, char in enumerate(raw):
                if char != '[':
                    continue
                try:
                    value, _ = decoder.raw_decode(raw[i:])
                    if isinstance(value, list) and all(isinstance(item, dict) for item in value):
                        channels = value
                        break
                except ValueError:
                    pass
            if channels is None:
                raise ValueError('tdl 未返回有效频道列表，请查看 logs/channels.log。')
            self.events.put(('channels', channels))
            self.events.put(('account', f'账号 {settings.namespace} 连接正常'))
        self.dispatch(work)

    def select_channel(self, event=None):
        selection = self.channel_pick.get()
        if selection in self.channels:
            self.vars['chat'].set(self.channels[selection])

    def stop(self):
        if self.runner:
            self.runner.stop()
            self.status.set('正在停止；请等待子进程退出…')
            self.stop_button.configure(state='disabled')

    def history(self):
        try:
            ledger = Ledger(BASE / 'history.json')
        except Exception as error:
            messagebox.showerror('记录无法读取', str(error), parent=self)
            return
        dialog = tk.Toplevel(self)
        dialog.title('上传记录 · 先核对频道再解除重试限制')
        dialog.geometry('980x470')
        dialog.transient(self)
        dialog.grab_set()
        ttk.Label(dialog, text='已确认成功的文件自动跳过。待核对记录可能已发送，请先检查频道，避免重复上传。',
                  padding=12).pack(anchor='w')
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill='both', expand=True)
        tree = ttk.Treeview(frame, columns=('state', 'account', 'chat', 'time', 'path'), show='headings')
        for col, name, width in [('state', '状态', 85), ('account', '账号', 100), ('chat', '频道', 120),
                                  ('time', '时间', 150), ('path', '源文件路径', 420)]:
            tree.heading(col, text=name)
            tree.column(col, width=width)
        scroll = ttk.Scrollbar(frame, orient='vertical', command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')
        for key, value in reversed(list(ledger.records.items())):
            state = '已确认成功' if value['status'] == 'confirmed' else '待核对'
            tree.insert('', 'end', iid=key, values=(state, value.get('account'), value.get('chat'), value.get('time'), value['path']))
        def release():
            keys = tree.selection()
            if not keys:
                return
            if not messagebox.askyesno('确认允许重发', f'已核对频道，并允许选中的 {len(keys)} 个文件再次上传吗？\n'
                                      '这会解除发送记录；已在频道出现的内容可能被重复发送。', parent=dialog):
                return
            backup = BASE / 'logs' / ('history-before-release-' + str(time.time_ns()) + '.json')
            try:
                atomic_json(backup, ledger.records)
                for key in keys:
                    ledger.records.pop(key, None)
                ledger.save()
                for key in keys:
                    tree.delete(key)
            except Exception as error:
                messagebox.showerror('记录未解除', str(error), parent=dialog)
        ttk.Button(dialog, text='已核对频道，解除选中记录以允许重发', command=release).pack(pady=12)

    def open_folder(self, name):
        path = BASE / name
        path.mkdir(parents=True, exist_ok=True)
        os.startfile(str(path))

    def write_log(self, text):
        self.logbox.configure(state='normal')
        self.logbox.insert('end', time.strftime('%H:%M:%S  ') + text + '\n')
        if int(self.logbox.index('end-1c').split('.')[0]) > 400:
            self.logbox.delete('1.0', '100.0')
        self.logbox.see('end')
        self.logbox.configure(state='disabled')

    def poll(self):
        try:
            for _ in range(200):
                kind, value = self.events.get_nowait()
                if kind == 'log':
                    self.write_log(value)
                elif kind == 'status':
                    self.last_status = value
                    self.status.set(value)
                elif kind == 'heartbeat':
                    self.status.set(self.last_status + f' · 当前步骤已用 {value} 秒')
                elif kind == 'progress':
                    self.progress.configure(maximum=max(value[1], 1), value=value[0])
                elif kind == 'scanned':
                    self.show_files(*value)
                elif kind == 'account':
                    self.account.set(value)
                elif kind == 'proxy_found':
                    url, source = value
                    self.vars['proxy'].set('')
                    self.vars['auto_proxy'].set(True)
                    self.status.set(f'已找到代理：{url}（{source}）；无需 TUN 模式。')
                    self.write_log(f'检测到可用代理 {url}（{source}）。已留空代理框，运行时将自动使用。')
                elif kind == 'proxy_none':
                    self.status.set('未发现可用代理。请开启代理软件的系统代理后再试。')
                    self.write_log('未发现可用代理。请开启代理软件（Clash/v2rayN 等）的“系统代理”开关。')
                elif kind == 'channels':
                    sendable = {"channel", "group", "supergroup"}
                    self.channels = {str(item.get("visible_name") or item.get("title") or "\u672a\u547d\u540d\u804a\u5929") + "  [" + str(item.get("id")) + "]": str(item.get("id"))
                                     for item in value if item.get("type") in sendable and item.get("id") is not None}
                    self.channel_pick.configure(values=list(self.channels))
                    self.write_log(f'已读取 {len(self.channels)} 个频道；读取到的频道不一定有发送权限。')
                    self.status.set('频道列表已更新，请选择目标频道。')
                elif kind in ('error', 'cancelled'):
                    self.last_status = '任务停止，请查看日志。'
                    self.status.set(self.last_status)
                    self.write_log(value)
                    if kind == 'error':
                        messagebox.showerror('任务未完成', value[:2200], parent=self)
                elif kind == 'finished':
                    summary = f'本次确认成功 {value["confirmed"]} 项，删除源文件 {value["deleted"]} 项，跳过已成功 {value["skipped"]} 项。'
                    self.status.set(summary)
                    self.write_log(summary)
                elif kind == 'idle':
                    self.set_busy(False)
        except queue.Empty:
            pass
        self.after(150, self.poll)

    def close(self):
        if self.busy:
            if messagebox.askyesno('任务仍在运行', '停止当前任务？停止完成后可关闭窗口。', parent=self):
                self.stop()
            return
        self.save()
        self.destroy()

def main():
    BASE.mkdir(parents=True, exist_ok=True)
    (BASE / 'logs').mkdir(exist_ok=True)
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    # Lock the shared history/config before allowing a second instance to write them.
    import msvcrt
    try:
        lock_path = BASE / 'app.lock'
        lock = lock_path.open('a+b')
    except PermissionError:
        fallback = Path(os.environ.get('LOCALAPPDATA', str(BASE))) / 'TDL相册助手'
        fallback.mkdir(parents=True, exist_ok=True)
        lock = (fallback / 'app.lock').open('a+b')
    lock.seek(0)
    if not lock.read(1):
        lock.write(b'0')
        lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        ctypes.windll.user32.MessageBoxW(0, '相册助手已经在运行，请切换到已有窗口。', 'TDL 相册助手', 64)
        lock.close()
        return
    try:
        app = App()
        if '--smoke-test' in sys.argv:
            app.update_idletasks()
            def report():
                atomic_json(BASE / 'logs' / 'ui-smoke-test.json', dict(ok=True, title=app.title(),
                    size=app.geometry(), controls=len(app.controls), frozen=bool(getattr(sys, 'frozen', False))))
                app.destroy()
            app.after(1200, report)
        app.mainloop()
    except Exception:
        import traceback
        (BASE / 'logs' / 'startup-error.log').write_text(traceback.format_exc(), encoding='utf-8')
        ctypes.windll.user32.MessageBoxW(0, '程序异常，详情已保存到 logs/startup-error.log。', 'TDL 相册助手', 16)
        raise
    finally:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        lock.close()

if __name__ == '__main__':
    main()
