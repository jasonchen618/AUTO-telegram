# TDL 相册助手

这是 TDL 相册助手的源码仓库。它提供一个中文 Windows 桌面程序，用于上传用户自有或已获授权的图片、视频和混合相册。

## 快速开始

先准备 Windows x64 依赖，放入 `bin`：

- `tdl.exe`，需要支持 `upload --group --photo --rm`。
- `tdl-io.exe`，支持 `login-io` 子命令，用于软件内登录（无 CMD 窗口）。
- `ffmpeg.exe` 和 `ffprobe.exe`。

然后安装构建依赖并打包：

```powershell
python -m pip install -r requirements-build.txt
.\build.ps1
```

打包结果是 `release\TDL相册助手.exe`，这是可单独分发的单文件版本。首次运行时会自动解包内置的 tdl 和 FFmpeg，随后在 EXE 所在目录生成账号会话、配置、日志和工作副本。首次解包和后续视频处理需要临时磁盘空间。

由于内置 tdl 与 FFmpeg，当前构建的单文件 EXE 约 207 MiB。GitHub 普通仓库单文件限制为 100 MiB，请通过 GitHub Release 上传 `release\TDL相册助手.exe`，或先安装 Git LFS；不要用普通 Git commit 强行提交。

源码直接运行：

```powershell
$env:PYTHONPATH = "$PWD\src"
python .\src\app.py
```

## 功能

- **软件内登录**：扫码 / 手机号验证码 / 两步验证密码都在软件窗口内完成，不弹 CMD 窗口，二维码由 `qrcode` 库从 token URL 生成（支持扫码识别）。
- **免 TUN 模式**：自动探测本机代理（系统代理、Clash/v2rayN/sing-box/mihomo 配置、常见端口、环境变量），并经真实 socks5/HTTP CONNECT 握手验证后自动应用到登录、上传、下载；也可在界面手动填代理或点“检测代理”。
- 支持图片、视频及图片/视频混合相册。
- 按文件夹分组，最多 10 个媒体一条相册消息，超出自动拆分。
- 根据文件夹名生成标签，上传前可以编辑。
- 图片规范化为 JPEG；视频重封装或转码为适合在线播放的 H.264/AAC MP4。
- 使用工作副本和发送账本；只有确认 Telegram 成功发送且源文件未变化时才允许删除源文件。
- 发送中断或结果不确定时阻止直接重发，先在“上传记录”中核对频道。

## 目录

`src` 是应用源码，`tests` 是离线测试，`docs` 保存设计和实现计划，`licenses` 保存第三方许可说明，`bin` 只放本机运行依赖。

`release` 只用于本地生成的单文件发布物，EXE 被 `.gitignore` 排除。GitHub Release 的附件建议同时上传 `release\SHA256SUMS.txt`。

账号会话、配置、历史、日志和工作副本都在运行目录中生成，已被 `.gitignore` 排除。不要把 Telegram 登录会话或任何真实媒体文件提交到仓库。

## 测试

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
```

测试只生成临时图片、短视频和模拟上传结果，不登录 Telegram，也不发送真实消息。核心测试不需要外部二进制；视频转换测试会在 `bin` 中缺少 FFmpeg 时明确跳过，放入 `ffmpeg.exe` 和 `ffprobe.exe` 后才运行。

## License

本项目包装代码采用 MIT，见 `LICENSE`。tdl、FFmpeg、Pillow 和 PyInstaller 仍分别受其上游许可证约束，见 `THIRD_PARTY.md` 与 `licenses`。
