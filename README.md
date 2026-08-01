# 星球转发助手

Windows 知识星球星主文章转发工具。2.0 支持多个知识星球按规则发送到微信群或个人好友，并在发布满 10 分钟后抓取最新正文和完整评论。

产品行为以 [星球转发助手-产品规格.md](./星球转发助手-产品规格.md) 为准。

## 开发运行

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m xingqiu_forwarder
```

正式安装包会自带 Python、Chromium、知识星球 CLI 和微信自动化组件，最终用户不需要安装 Codex、Python、Node.js 或 Chrome。

## 构建封闭测试安装包

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\build.ps1
```

构建会先运行测试，再生成 `dist\星球转发助手`，最后使用 Inno Setup 生成：

- `release\xingqiu-forwarder-2.1.0-setup.exe`
- `release\xingqiu-forwarder-2.1.0-setup.exe.sha256`

安装包按当前 Windows 用户安装，不要求管理员权限；测试图在程序内固定只能发送到“文件传输助手”。

## 迁移目标微信群配置

应用会自动维护 UTF-8 编码的 `C:\Users\<用户名>\Documents\星球转发助手群配置\目标微信群.txt`。添加、删除、排序或成功导入目标群后，文件会自动更新；每行一个完整群名，行顺序就是发送顺序。应用启动时只在文件不存在时创建，不会覆盖尚未导入的手工修改。

复制或编辑后，在“微信群”页面点击“导入配置文件”，直接选择 `目标微信群.txt`。应用会先预览并在当前微信中逐个验证群名；只有全部验证通过才会替换当前列表。已经排队的任务仍使用排队时保存的群名。应用不会自动监听或导入文件变化，避免编辑到一半时意外改变真实发送目标。
