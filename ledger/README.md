# Ledger Skill 1.1 · 安装与使用

把完整 ZIP 解压到本地。支持技能目录的宿主可将整个 `ledger/` 放入其技能目录并重新加载。例如 Codex 用户可放到 `~/.codex/skills/ledger/`，在新会话中用 `$ledger` 调用。其他智能体可加载 SKILL.md 和通用协议，并将 Python 脚本作为本地工具。没有技能加载器也能直接运行脚本。安装与实际账本分开，升级工具时保留项目账本。

需要 Python 3.9 或更新版本，仅用标准库。下列命令从解压后的 ledger 目录运行。Windows 使用可用的 `py -3` 替换 `python3`。全局参数写在中文命令前，路径含空格时加双引号。每一个项目使用专用账单目录，每个执行者传入稳定的 `--agent` 名称。

## 用自然语言交接一次

1. 在电脑 A 对智能体 M 说“建立账单，目标是交付产品设计”。之后正常工作。让 M 将已确定的约束、待办和设计文件记入对应版本。
2. 说“同步账单，生成离线交接包”。将**项目离线包**交给电脑 B。两端各自持有本工具。
3. 在 B 对智能体 N 说“同步账单，导入这个包”，再说“接入账单，接着 M 最后保存的设计做”。N 应复述接续的任务、版本及下一步。N 的新成果仍使用原任务号。
4. B 导出新包，A 导入。说“查看账单，两边各做了什么”。出现分歧时可以浏览双方版本。在决定采用的内容后说“刷新账单”，即可保存这次正式汇总。

## 直接运行

```sh
python3 scripts/ledger.py --root ./book-A --agent M 建立账单 --title 产品设计 --brief "为离线评审者交付可携带的设计稿，以能在另一台电脑恢复原稿并核对范围为完成标准"
python3 scripts/ledger.py --root ./book-A --agent M 接入账单 --brief-review "已核对交付范围，本轮仍按原设计执行" --note 确认交付范围 --task "new=设计中" --context templates/context.json
python3 scripts/ledger.py --root ./book-A 查看账单
python3 scripts/ledger.py --root ./book-A --agent M 同步账单 --export 交接-01.zip
python3 scripts/ledger.py --root ./book-B --agent N 同步账单 --import 交接-01.zip
```

以上可以直接试运行，context.json 是示范内容，实际项目请先填写。接入输出的 chat、version 和 tasks 键分别是对话号、版本号及任务号。以下尖括号表示替换为真实值。

```sh
python3 scripts/ledger.py --root ./book-B --agent N 接入账单 --brief-review "本轮接续设计交付，验收标准沿用原说明" --base "<A的版本号>" --note 接手设计
python3 scripts/ledger.py --root ./book-B --agent N 接入账单 --brief-review "本轮接续设计交付，验收标准沿用原说明" --chat "<B的对话号>" --base "<B刚加载的版本号>" --note 设计定稿 --task "<任务号>=已完成" --file "成果/设计.md=./设计.md"
python3 scripts/ledger.py --root ./book-B 查看账单 --search 设计定稿
python3 scripts/ledger.py --root ./book-B 查看账单 --version "<任意V或M编号>"
python3 scripts/ledger.py --root ./book-B --agent N 刷新账单 --brief-review "本次汇总与原范围一致" --authorization "本轮用户指令：刷新账单"
python3 scripts/ledger.py --root ./book-B --agent N 恢复账单 --version "<旧版本号>" --to ./从旧版继续
```

恢复结果的 book 为新账单目录。使用返回的 branches 中对应 chat 和 version 继续接入。files 目录按对话隔离各版本的成果。查看任意历史版本会列出文件逻辑路径和可校验的摘要。读取单个文件字节也可直接按数据格式解码 blobs。

**已有长对话**　从当前对话开始，读取有权限的导出资料，把原文放在清单目录内。按 templates/history.json 填写 roots、sources、refs 和证据文件路径。首次执行 `建立账单 --brief "项目整体说明" --history 清单.json`；之后用 --brief-review 填写本次复核的结论，或用 --brief 和 --brief-base 提交完善后的整体说明。示范清单配有标注为示例的小段原文，另有一个刻意缺失的引用，可在独立测试目录试用。对同一历史对话有多份有明确顺序的真实存档时，按时间先后逐次导入清单，保持来源标识一致，保留每份真实证据。未经保存的中间状态只能通过带证据的重建记录表达。

**冲突与接续**　同一对话的并行头出现在 heads。确认两版后，用 `接入账单 --brief-review "已核对本次合并范围" --chat C… --base V甲 --merge-parent V乙` 新建合并版。文件和上下文默认继承甲；采用乙的内容时用 --file、--context 和 --drop 明确写入。跨对话合作用 --dep V乙，并用 --task 记录已经决定的任务结果。合并后复查 heads、tasks 和 conflicts。单纯刷新总账单会如实收录待决分歧。

**完整性交付**　运行 `python3 -m unittest discover -s tests -v` 可复测。安装包的 MANIFEST.sha256 按相对路径记录每份交付文件的 SHA-256（清单自身除外）。项目离线包只用于项目内数据同步。每次导出选用新的文件名。

**规模与权限**　此版按完整项目读写 JSON，适合少量至中等规模文档。离线包 bundle.json 展开上限为 256 MiB，含 Base64 文件数据。二进制快照、对话、历史版本及旧成果均随整包传递，接收者需要获准读取整个项目。完整性摘要用于发现损坏；来源身份依赖可信传输、用户和宿主权限。自动维护需要智能体在当前轮实际运行工具，关闭对话后没有后台监听。测试环境和结果见验证报告。

## 1.1 可视化总览

解压 1.1 后加载新版 SKILL.md。在项目对话里说“查看账单”，即可获得本机当前项目的离线 HTML。运行 `查看账单 --html` 会在账本旁更新固定的“账本名-项目总览.html”。也可指定新的文件名保存一份独立副本：

```sh
python3 scripts/ledger.py --root ./book-A 查看账单 --html ./项目总览-01.html
```

按正式历史快照查看时加 `--version M编号`。页面可展开历史记录、点击来源版本，并保留并行成果和分歧。详见 [总览文件设计](references/overview.md)。

## 首次说明与持续修订

先告诉智能体项目要解决的问题、交付成果和完成标准。智能体将完整说明保存在初版 M。每次记账先复核说明；本轮形成新的项目范围或验收条件时，更新说明和进展可以在一次写入中完成。同一段说明可跨对话、跨设备接续。只需说“查看账单”，首页将显示全部当前说明版本。

从 1.0 升级无需重建或替换账本。查看旧版本会如实显示说明缺失；用 `建立账单 --brief "补录的完整项目说明"` 追加首份说明。后续修订用 `--brief "修订后全文" --brief-base 实际读过的M或V编号`。并行修订合并时重复 --brief-base 引用各来源。项目各执行端应使用 1.1 以执行必填及复核校验。
