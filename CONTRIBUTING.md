# 贡献指南

感谢你对 Watchdog-Lite 的兴趣！

## 🐛 报告问题

如果你发现了 bug 或有功能建议，请：

1. 先搜索现有的 [Issues](https://github.com/dlliuy/watchdog-lite/issues) 确认没有重复
2. 使用 Issue 模板提交问题，包含：
   - 环境信息（OS、Python 版本、OpenClaw 版本）
   - 重现步骤
   - 预期行为 vs 实际行为
   - 相关日志

## 🔧 提交代码

1. **Fork 仓库**
   ```bash
   git clone https://github.com/YOUR_USERNAME/watchdog-lite.git
   ```

2. **创建分支**
   ```bash
   git checkout -b feature/your-feature-name
   ```

3. **编写代码**
   - 遵循现有代码风格
   - 添加必要的注释
   - 确保不引入新的安全问题

4. **测试**
   ```bash
   # 手动测试 Worker
   cd worker
   python3 server.py

   curl http://127.0.0.1:37779/health
   ```

5. **提交**
   ```bash
   git commit -m "feat: 简洁描述你的改动"
   git push origin feature/your-feature-name
   ```

6. **创建 Pull Request**
   - 描述改动内容和原因
   - 关联相关的 Issue

## 📝 代码规范

### Python (Worker)
- 使用 4 空格缩进
- 函数添加简单注释
- SQL 查询使用参数化语句（防止注入）

### JavaScript (Plugin)
- 使用 ES6+ 语法
- async/await 替代回调
- 事件处理使用 try-catch

## 🏗️ 项目结构

```
watchdog-lite/
├── index.js              # OpenClaw 插件入口 (两阶段架构)
├── openclaw.plugin.json  # 插件配置
├── worker/
│   ├── server.py         # REST API + 规则引擎 + Phase 2 LLM 分析
│   ├── db.py             # SQLite + FTS5 + 自动迁移
│   ├── compressor.py     # [废弃] v3.3 LLM 压缩, v4 不再使用
│   └── requirements.txt
└── plugin/skills/
    └── watchdog/SKILL.md
```

## 📋 开发清单

提交 PR 前请确认：

- [ ] 代码没有硬编码的密钥/密码
- [ ] 新功能有对应文档更新
- [ ] 修改了配置项时更新 README
- [ ] 提交信息清晰描述改动

---

有问题？欢迎在 [Discussions](https://github.com/dlliuy/watchdog-lite/discussions) 讨论！