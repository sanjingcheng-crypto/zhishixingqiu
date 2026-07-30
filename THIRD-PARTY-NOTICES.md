# 第三方组件声明

星球转发助手是第三方自动化工具，与知识星球、微信及其运营主体无隶属或官方合作关系。

本封闭测试构建包含下列主要第三方组件：

- `@zsxq/cli-win32-x64` 0.4.9，Apache License 2.0。以独立的 `vendor/zsxq-cli/zsxq-cli.exe` 分发。
- pyweixin 微信自动化组件，LGPL 2.1。以可替换的 `vendor/pyweixin/pyweixin` Python 源码目录分发，未静态封入主程序。
- Playwright 1.61.0 与其 Chromium 运行时，Apache License 2.0 及 Chromium 自带的第三方许可。
- PySide6 6.11.1，LGPL 3.0-only 或 GPL 许可；本程序按 LGPL 3.0 使用动态链接库。
- Python 3.12、Pillow、pywin32、pywinauto、psutil 及其他 Python 运行依赖，按各组件随附许可证使用。

完整许可证文本位于安装目录的 `vendor/licenses`。精确依赖版本同时记录在安装目录的 `DEPENDENCIES.txt`。

本项目没有修改 `@zsxq/cli-win32-x64` 或 pyweixin 的第三方源文件。需要替换 LGPL 组件时，可在保持接口兼容的前提下替换 `vendor/pyweixin` 目录。
