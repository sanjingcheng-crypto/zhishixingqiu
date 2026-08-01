# 监控启用是无 Qt 的原子工作流

监控启用由独立于 Qt 的 deep module 完成，MainWindow 只收集用户确认并呈现结果。账号授权、已确认路线、主题基线和 Windows 后台计划必须全部成功，监控才进入启用状态；任何一步失败都完整回滚。我们先深化这一条高风险工作流，不一次性拆分整个 MainWindow。

## Consequences

后台命令、安装验证和测试复用同一 implementation；核心工作流测试不依赖 QWidget、MessageBox 或 QThread。
