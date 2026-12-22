# Ledger Skill · 树状项目台账

用 **建立、接入、迁移、整合、查看** 五个动作管理项目、子模块和任意深度的下级节点。

| 示例 | 用途 |
|---|---|
| 建立 SPI/RTL/RX | 在已有的 SPI/RTL 下建立接收模块 |
| 接入 SPI/RTL/RX | 在新对话中按目录接续工作 |
| 迁移 SPI/RTL | 把该节点交给另一个对话，指定异地时生成子树包 |
| 整合 SPI | 从各模块的当前成果组装成品 |
| 查看 SPI/RTL | 查看当前节点及后代的并行进度 |

对话标题会显示层级、角色、交接代次和任务，例如 `【L2·主·02】SPI/页面｜首页联调`。接管后原负责人转为补充角色，可以继续提交候选。支持改名的宿主由智能体同步侧栏，命令行输出标题和待同步清单。

- [2.0 rc3 对话命名与交接](dist/Ledger-Skill-V2.0-rc3.zip) · [SHA-256](dist/Ledger-Skill-V2.0-rc3.zip.sha256) · [角色和命名](ledger/references/conversations.md)
- [2.0 rc2 带历史回退的候选包](dist/Ledger-Skill-V2.0-rc2.zip) · [SHA-256](dist/Ledger-Skill-V2.0-rc2.zip.sha256)
- [回退与撤销](ledger/references/history.md) · [修改历史和同类问题核对](ledger/references/changes.md)
- [使用、迁移与 rc1 升级](ledger/README.md) · [技能入口](ledger/SKILL.md) · [验证报告](ledger/验证报告.md)
- [1.1 兼容说明](ledger/references/legacy.md) · [1.1 原始包](dist/Ledger-Skill-V1.1.zip) · [SHA-256](dist/Ledger-Skill-V1.1.zip.sha256)
- [1.1 总览设计](ledger/references/overview.md) · [1.1 离线交互示例](examples/project-overview.html)

使用 Python 3.9+ 从仓库根目录运行 `python3 -B -m unittest discover -s ledger/tests -v`。树状副本与原 1.x 账本分开保存。
