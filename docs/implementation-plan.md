# TDL 相册助手 Implementation Plan

**Goal:** 交付中文 Windows 图片/视频相册上传工具。
**Architecture:** Tk 主线程负责界面；工作线程负责媒体处理和 tdl 子进程；模型层负责清单、配置及持久化账本。
**Tech Stack:** Python 3.12、Tkinter、Pillow、tdl-group、FFmpeg、PyInstaller。
**Spec:** docs/design.md，用户已在会话批准并要求开始制作。

## Global Constraints

- 所有文件及生成物位于用户选择的应用目录。
- 保留既有脚本和会话；不自动执行真实上传。
- argv 数组启动子进程；密码只在 tdl 交互窗口输入。
- 每批最多 10 项；已确认发送且来源未变化才能删除源文件。

## Task 1：模型与账本

- [x] src/model.py 实现 Settings、MediaFile、scan、batches、Ledger、delete_confirmed。
- [x] tests/test_core.py 验证频道规范化、过滤和分批、文件变化及 pending 防重试。
- [x] JSON 用 flush/fsync/os.replace 原子保存，确认后先保存记录再删除源文件。

## Task 2：媒体和发送

- [x] src/engine.py 实现 Runner.run、stop、prepare；通过回调传递消息。
- [x] Pillow 处理 JPEG；ffprobe 检查视频，ffmpeg remux/transcode 支持中止。
- [x] 只对工作副本传 --rm，验证全部副本消失，失败保留并阻止自动重试。
- [x] fake tdl 验证退出码 0 但失败、成功删除、取消、来源变化及重复发送保护。

## Task 3：桌面和交付

- [x] src/app.py：账号、代理、登录、文件夹、频道、标签编辑、预览、开始/停止和记录管理。
- [x] build.ps1、README.md、启动入口：项目内构建并发布便携目录。
- [x] 合成图片/MP4 测试、源码界面及打包 exe smoke test。
