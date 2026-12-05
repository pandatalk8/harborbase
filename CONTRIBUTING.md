# 贡献指南

欢迎通过 Issue 讨论问题，通过 Pull Request 改进实现和文档。开始前阅读 [README](README.md)、[架构设计](docs/architecture.md) 和 [AGENTS.md](AGENTS.md)。

## 开发环境

按[快速开始](docs/quickstart.md)安装，依赖锁定在 requirements.lock。CLI 和 Dashboard 无 npm 运行依赖。修改 Python 依赖时同步维护 requirements.txt 与 lock，并检查目标 Python 版本。

## 验证

```bash
npm run check
.venv/bin/pip check
docker compose config --quiet
.venv/bin/pytest tests/test_integration.py -v
```

集成测试会创建两个真实组织和项目，保留容器和数据。使用专用环境；现阶段没有自动清理命令，不要在重要数据环境重复执行。涉及 Dashboard 的改动还应在浏览器验证实际操作和窄屏布局。

## 提交和评审

1. 创建描述清晰的分支，限制改动范围。
2. 解释触发场景、行为变化、验证方法和限制。
3. 变更 API / CLI 时同步更新 schema 与教程；涉及权限和恢复时增加有意义的集成测试。
4. 使用 feat、fix、docs、test、refactor 等提交前缀。
5. 不提交 .env、.data、数据库、真实令牌或带秘密的截图。

安全问题先阅读 [SECURITY.md](SECURITY.md)。第三方组件保持原许可证；自研贡献按仓库 MIT 许可证提供。请勿宣称尚未验证的 OAuth、100 项目容量或生产可用性。
