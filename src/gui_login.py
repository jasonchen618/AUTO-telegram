"""软件内 Telegram 登录窗口：驱动 tdl login-io 的 JSON 行协议，全程无 CMD 窗口。

- 二维码：收到 qr 事件后，用 PIL 在本机渲染成 PNG 并显示在窗口
- 验证码 / 两步密码：收到 need 事件后，在窗口内输入并回传
- 登录结果：success / error 事件回写界面

由 app.py 以 Toplevel 方式弹出；也可独立运行：
    python gui_login.py <namespace> <proxy> <qr|code>
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from tkinter import messagebox, ttk
import tkinter as tk

from PIL import Image, ImageDraw, ImageTk

BASE = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[1]
TDL_IO = BASE / 'tdl-io.exe'
TDL_BUNDLED = BASE / 'bin' / 'tdl.exe'
TDL_SOURCE = BASE.parent / 'tdl-io.exe'


def runtime_env(base: Path) -> dict:
    env = os.environ.copy()
    env['NO_COLOR'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    return env


def find_tdl() -> Path:
    # onefile 打包后 sys._MEIPASS 是资源解压目录，tdl-io.exe 被放到根与 bin 两处。
    meipass = Path(getattr(sys, '_MEIPASS', BASE))
    candidates = (
        TDL_IO, TDL_SOURCE, TDL_BUNDLED,
        meipass / 'tdl-io.exe',
        meipass / 'bin' / 'tdl-io.exe',
    )
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return TDL_IO


def make_qr_image(url: str, path: Path, ascii_qr: str = '') -> bool:
    """用 token URL 生成清晰的二维码 PNG。

    主路径用 qrcode 库（最可靠）；ASCII 仅作后备，且按 tdl 的
    ToSmallString 半块字符语义正确解析：▀=上黑下白, ▄=上白下黑, █=全黑。
    """
    # 主路径：qrcode 库直接从 URL 生成，带白边、放大显示
    try:
        import qrcode
        from qrcode.constants import ERROR_CORRECT_M
        qr = qrcode.QRCode(version=None, error_correction=ERROR_CORRECT_M,
                           box_size=12, border=4)
        qr.add_data(url)
        qr.make(fit=True)
        img = qr.make_image(fill_color='black', back_color='white').convert('RGB')
        img.save(path)
        return True
    except Exception:
        pass
    # 后备 1：qrencode 命令行
    try:
        subprocess.run(['qrencode', '-s', '10', '-m', '4', '-o', str(path), url], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        if path.exists():
            return True
    except Exception:
        pass
    # 后备 2：正确解析 tdl 的 ASCII 半块字符（每字符 = 上下两个像素）
    if ascii_qr:
        try:
            lines = [ln.rstrip('\n') for ln in ascii_qr.splitlines() if ln.strip()]
            cell = 10          # 每个半块像素放大 10 倍
            pad = 40           # 四周留白，提高扫码识别率
            cols = max(len(ln) for ln in lines)
            img = Image.new('RGB', (cols * cell + pad * 2, len(lines) * cell * 2 + pad * 2), 'white')
            draw = ImageDraw.Draw(img)
            for r, line in enumerate(lines):
                for c, ch in enumerate(line):
                    x = pad + c * cell
                    y = pad + r * cell * 2
                    if ch == '\u2588':          # 全黑
                        draw.rectangle([x, y, x + cell - 1, y + cell * 2 - 1], fill='black')
                    elif ch == '\u2580':        # 上半黑
                        draw.rectangle([x, y, x + cell - 1, y + cell - 1], fill='black')
                    elif ch == '\u2584':        # 下半黑
                        draw.rectangle([x, y + cell, x + cell - 1, y + cell * 2 - 1], fill='black')
            img.save(path)
            return True
        except Exception:
            pass
    return False


class LoginWindow(tk.Toplevel):
    def __init__(self, master, namespace: str, proxy: str, mode: str):
        super().__init__(master)
        self.title('Telegram 软件内登录')
        self.geometry('600x760')
        self.minsize(560, 700)
        self.transient(master)
        self.namespace = namespace
        self.proxy = proxy
        self.mode = mode
        self.events: queue.Queue = queue.Queue()
        self.proc: subprocess.Popen | None = None
        self.qr_photo = None
        self.qr_path = BASE / 'logs' / 'login-qr.png'
        self.qr_path.parent.mkdir(parents=True, exist_ok=True)
        self.result = False
        self._answer_kind = ''
        self._layout()
        self.protocol('WM_DELETE_WINDOW', self.on_close)
        self.after(120, self.poll)
        self.after(200, self.start)

    def _layout(self):
        head = ttk.Frame(self, padding=16)
        head.pack(fill='x')
        ttk.Label(head, text='Telegram 软件内登录', font=('Microsoft YaHei UI', 17, 'bold')).pack(anchor='w')
        ttk.Label(head, text=f'账号：{self.namespace}    模式：{"扫码" if self.mode == "qr" else "手机号"}',
                  foreground='#587186').pack(anchor='w', pady=(3, 0))
        self.status = tk.StringVar(value='正在连接 Telegram…')
        ttk.Label(self, textvariable=self.status, wraplength=560, padding=(16, 4)).pack(fill='x')

        self.qr_label = ttk.Label(self, background='white', relief='groove')
        self.qr_label.pack(pady=8)
        self.hint = tk.StringVar(value='')
        ttk.Label(self, textvariable=self.hint, foreground='#6a7d8e',
                  wraplength=560, justify='center').pack(fill='x', padx=16)

        self.answer_frame = ttk.Frame(self, padding=16)
        self.answer_var = tk.StringVar()
        self.answer_label = ttk.Label(self.answer_frame, text='')
        self.answer_label.pack(anchor='w')
        self.answer_entry = ttk.Entry(self.answer_frame, textvariable=self.answer_var, width=40)
        self.answer_entry.pack(fill='x', pady=6)
        self.answer_entry.bind('<Return>', lambda e: self.send_answer())
        self.answer_btn = ttk.Button(self.answer_frame, text='提交', command=self.send_answer)
        self.answer_btn.pack()
        self.answer_frame.pack(fill='x')
        self.answer_frame.pack_forget()

        self.log = tk.Text(self, height=8, font=('Microsoft YaHei UI', 9),
                           background='#172c44', foreground='#dce8f3', relief='flat')
        self.log.pack(fill='both', expand=True, padx=16, pady=(6, 16))

    def write(self, text: str):
        self.log.insert('end', time.strftime('%H:%M:%S ') + text + '\n')
        self.log.see('end')

    def start(self):
        exe = find_tdl()
        if not exe.exists():
            messagebox.showerror('缺少组件', f'找不到支持软件内登录的 tdl 程序：\n{exe}', parent=self)
            self.status.set('缺少 tdl-io.exe 组件')
            return
        args = [str(exe), '--storage', f'type=bolt,path={BASE / "data"}',
                '--ns', self.namespace, '--reconnect-timeout', '1m']
        proxy = self.proxy.strip()
        source = '手动指定'
        if not proxy:
            try:
                from proxy_detect import detect
                found = detect()
                if found:
                    proxy, source = found[0], f'自动探测（{found[1]}）'
            except Exception:
                pass
        if proxy:
            args += ['--proxy', proxy]
            self.write(f'代理：{proxy}（{source}），无需 TUN 模式。')
        else:
            self.write('未发现可用代理，将尝试直连（可能需要开启代理软件的系统代理）。')
        args += ['login-io', '--mode', self.mode]
        creation = 0x08000000 if os.name == 'nt' else 0  # CREATE_NO_WINDOW
        try:
            self.proc = subprocess.Popen(
                args, cwd=str(BASE), env=runtime_env(BASE),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=creation, bufsize=1, text=True, encoding='utf-8', errors='replace')
        except Exception as e:
            messagebox.showerror('启动失败', str(e), parent=self)
            self.status.set('启动失败')
            return
        threading.Thread(target=self.reader, daemon=True).start()
        self.write('已启动登录进程（无 CMD 窗口）。')

    def reader(self):
        proc = self.proc
        if not proc or not proc.stdout:
            return
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self.events.put(json.loads(line))
            except json.JSONDecodeError:
                self.events.put({'event': 'status', 'message': line})
        self.events.put({'event': '_exit', 'code': proc.poll()})

    def handle(self, msg: dict):
        if not self.winfo_exists():
            return
        ev = msg.get('event')
        if ev == 'status':
            self.status.set(msg.get('message', ''))
            self.write(msg.get('message', ''))
        elif ev == 'qr':
            url = msg.get('url', '')
            self.hint.set('用手机 Telegram → 设置 → 设备 → 连接桌面设备 → 扫描二维码')
            if make_qr_image(url, self.qr_path, msg.get('ascii', '')):
                img = Image.open(self.qr_path)
                img.thumbnail((420, 420))
                self.qr_photo = ImageTk.PhotoImage(img)
                self.qr_label.configure(image=self.qr_photo)
                self.write('二维码已生成：' + str(self.qr_path))
            elif msg.get('ascii'):
                self.hint.set('二维码库不可用，请使用日志中的 ASCII 二维码')
                self.write(msg['ascii'])
            else:
                self.hint.set('二维码链接：' + url[:120])
        elif ev == 'need':
            kind = msg.get('kind')
            # 关键：必须 pack 在日志框之前，否则 expand 的日志会把输入框挤到窗口外。
            self.answer_frame.pack(fill='x', before=self.log)
            labels = {'phone': '请输入手机号（含国家码，如 +8613800000000）：',
                      'code': '请输入 Telegram 发来的验证码：',
                      'password': '请输入两步验证密码（2FA）：'}
            label = labels.get(kind, msg.get('prompt', '请输入：'))
            self.answer_label.configure(text=label)
            self.answer_var.set('')
            self._answer_kind = kind
            self.status.set('等待输入：' + label)
            self.answer_entry.configure(show='*' if kind == 'password' else '')
            self.answer_entry.focus_set()
            self.answer_btn.focus_set()
            self.answer_entry.focus_force()
            self.write('需要输入：' + label)
        elif ev == 'success':
            self.status.set(f'登录成功：ID {msg.get("user_id")} @{msg.get("username", "")}')
            self.write(f'登录成功！ID={msg.get("user_id")} username={msg.get("username")}')
            self.result = True
            messagebox.showinfo('登录成功', '账号已登录，现在可以上传和读取频道。', parent=self)
            self.on_close()
        elif ev == 'error':
            self.write('错误：' + msg.get('message', ''))
            self.status.set('登录失败：' + msg.get('message', '')[:120])
        elif ev == '_exit':
            if not self.result:
                self.write(f'登录进程已退出（code={msg.get("code")}）')
                if '成功' not in self.status.get():
                    self.status.set('登录已结束。如未成功，请重试。')
        else:
            self.write(str(msg))

    def send_answer(self):
        value = self.answer_var.get().strip()
        if not value:
            return
        self.answer_frame.pack_forget()
        if self.proc and self.proc.stdin:
            try:
                self.proc.stdin.write(json.dumps({'action': 'answer', 'value': value}, ensure_ascii=False) + '\n')
                self.proc.stdin.flush()
            except Exception as e:
                self.write('提交失败：' + str(e))

    def on_close(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.write(json.dumps({'action': 'cancel'}) + '\n')
                self.proc.stdin.flush()
            except Exception:
                pass
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()
        self.destroy()

    def poll(self):
        if not self.winfo_exists():
            return
        try:
            for _ in range(100):
                self.handle(self.events.get_nowait())
        except queue.Empty:
            pass
        self.after(120, self.poll)


def main():
    if len(sys.argv) < 4:
        print('usage: gui_login.py <namespace> <proxy> <qr|code>')
        return 2
    root = tk.Tk()
    root.withdraw()
    win = LoginWindow(root, sys.argv[1], sys.argv[2], sys.argv[3])
    root.wait_window(win)
    return 0 if win.result else 1


if __name__ == '__main__':
    sys.exit(main())
