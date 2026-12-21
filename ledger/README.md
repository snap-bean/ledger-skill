# Ledger Skill 2.0 rc2

解压后把整个 `ledger/` 放入宿主技能目录，或直接从该目录运行脚本。Python 3.9+，仅依赖标准库。项目数据与技能分开。已安装旧版时先在独立位置试用本包，原始 1.x 账本可以继续使用旧工具。

## 五个动作

| 用户可以说 | 结果 |
|---|---|
| 建立 SPI，交付离线可打开的页面 | 建项目并登记本机标签 |
| 建立 SPI/页面，负责首页 | 在已有父节点下添加模块，无层级数限制，路径最长 240 字符 |
| 接入 SPI/页面 | 取得本模块工作摘要，旧会话继续工作 |
| 迁移 SPI/页面 | 生成一次性本机交接口令，接入时转移该节点负责人 |
| 迁移 SPI 到另一台电脑 | 将当前整棵树保存为可校验的 ZIP |
| 整合 SPI | 用本机当前已提交的一组版本组装成品 |
| 查看 SPI/页面 | 查看该节点及全部后代的对话状态、更新时间和待批事项 |
| 查看 | 列出本机项目入口 |

根、子、孙节点共用以上规则。路径区分大小写。首次建立用简单标签。对话已接入时可以只说动词，由智能体补全当前节点。没有唯一目标时先核对路径。

## 版本与回退

台账按修改自动保留历史。可以说“将 SPI 记为联调前”“查看 SPI 的历史”“整合 SPI 联调前的成品”或“将 SPI 回退到联调前”。原工作文件保持不变。操作范围、只读预览、撤销和回退授权见[历史与回退](references/history.md)。

**从 rc1 升级**　用原负责人执行 `迁移 项目 --remote 交接.zip`。在新工具中用 `--home 全新注册目录 --root 全新账本目录 接入 交接.zip`。后续沿用新的 --home 或设置 LEDGER_HOME。rc2 的目录与包格式为 3，rc1 格式 2 的原账本只供查询、整合和打包。rc1 不认识封存节点，禁止混写。技能版本和数据格式号分别演进。

## 试用

下列示例从技能目录执行。全局选项放在动词之前。每个不同的 --source 代表一个独立对话。智能体默认用宿主提供的 CODEX_THREAD_ID。原生 CLI 始终写完整路径。

```sh
python3 -B scripts/ledger.py --source A 建立 Demo --goal "离线打开首页" --entry index.html --require theme.css
python3 -B scripts/ledger.py --source A 建立 Demo/页面 --goal "交付引用 theme.css 的首页"
python3 -B scripts/ledger.py --source A 建立 Demo/样式 --goal "交付主题样式"
python3 -B scripts/ledger.py --source B 接入 Demo/页面
python3 -B scripts/ledger.py --source C 接入 Demo/样式
```

将下方 V页面、V样式替换为各自实际读到的 base。成果路径以最终成品目录为基准。例如来源文件在两个不同工程中，成品中仍可放在同一目录。

```sh
python3 -B scripts/ledger.py --source B 接入 Demo/页面 --base V页面 --state 已完成 --note "首页就绪" --file index.html=./web/index.html
python3 -B scripts/ledger.py --source C 接入 Demo/样式 --base V样式 --state 已完成 --note "样式就绪" --file theme.css=./css/theme.css
python3 -B scripts/ledger.py --source A 查看 Demo
python3 -B scripts/ledger.py --source A 整合 Demo --out ./预览-01
```

成功后打开 `预览-01/product/index.html`。同级的 `MANIFEST.json` 记录目标文件、节点、版本、摘要与检查结果。默认新建输出目录，不覆盖旧成品。可单独整合任意下级，子树以外的依赖需另行授权并登记。

## 目录、进度与按需读取

- 本机注册表在 `~/.ledger/registry.json`。可用 `LEDGER_HOME` 或 `--home 目录` 切换。受限工作区可选可写的项目目录作为 --home，后续沿用同一位置。默认账本为当前路径下的 `标签.ledger`，首次可用 `--root 新目录` 指定。每个账本的 `INDEX.json` 记录永久项目号、本副本根路径和数据库位置。
- 根节点和下级采用相同目录结构，SQLite 的 nodes 和 items 保存节点及定位信息，chats 记录各对话最后一次报告，events 追加历史，blobs 按内容摘要保存字节。每次更新在一个事务中完成。只在本机可靠文件系统上并发使用，同步盘不要直接共享运行中的数据库。
- `接入 路径` 返回目标、最近三条对话状态、最多八个直接子节点和八个条目名，不加载正文。more 为真可定向查看。首次接入子节点的对话成为该节点负责人，后续接入可并行工作。根负责人可以管理整个子树。
- `查看 路径 --items` 每页 50 条，`--offset 50` 翻页。正文用 `--detail 名称`，每页 2,000 字符。取回文件用 `--file 名称 --save-as 新文件`。历史用 `--history` 或 `--version V编号`。增量用 `--since 上次游标`，按返回 cursor 继续，more 表示还有下一页。游标只在当前副本有效。进度是最后实际写入的状态，不能据此判断会话在线。
- 修改目标用 `接入 路径 --base V编号 --goal 新说明`，仅节点或上级负责人可执行。目标、正文、文件的写入都需匹配节点的当前 base。独立的状态更新不会令其他对话的内容基线失效。状态和内容一起写时整笔提交或整笔回滚。
- 详细资料与可交付文件分开登记。整合只选当前文件，重复目标路径内容相同时去重，不同时列出来源，经用户决定后用 `--pick 相对路径=V编号`。选择只作用于本次整合。入口优先采用显式 --entry、节点约定、index.html 或唯一文件。建立时可重复 --require 声明必需文件。
- 工具会检查入口非空、目标路径、必需成果以及常见 HTML 和 CSS 本地引用。动态依赖、编译、外部运行时及业务验收交由项目现有工具验证。脚本本身不执行归档中的代码。不能把文件齐全等同于应用已运行。

## 本机与异地交接

```sh
python3 -B scripts/ledger.py --source A 迁移 Demo
python3 -B scripts/ledger.py --source D 接入 Demo H交接编号
python3 -B scripts/ledger.py --source D 迁移 Demo/页面 --remote 页面.zip
python3 -B scripts/ledger.py --home ./另一台设备 --source E 接入 页面.zip
```

- **本机**采用同一本账本。用返回的实际 H 编号接入，接管瞬间继承最新状态。重新签发使旧码失效。多人同时接管只有一个成功。仅移交目标节点负责人，其他协作者和下级记录保留。普通接入不会撤销负责人的身份。
- **原会话无法打开**且用户明确要求迁移至当前新会话时，先用 `查看 路径` 读取对应节点 epoch，再在尚未接入该项目的新会话运行 `迁移 路径 --recover 代次 --authorization 用户本次原话`。可接续已提交内容，未保存的聊天不在账本中。
- **异地**用 ZIP 携带 INDEX.json、HANDOFF.json、records.json、blobs、清单和接入提示。指定子节点时只导出其当前目录及历史、子孙节点和关联成果，不带祖先与兄弟的单独记录，指向范围外的反查许可不转移。节点自身已保存的正文或成果可能含其他项目资料，交付前须核对。包为明文，展开上限 256 MiB。
- 另一端接入到全新目录，保留原项目号和节点路径。导出不会撤销源设备的负责人，两个副本之后独立演进。应约定切换时点，核对导出后的新增工作。候选版不提供两份 2.0 副本自动合并或跨机在线锁。
- **反查**按 [技能入口](SKILL.md) 的申请流程执行。批注仅对申请会话和该条目版本有效，正文修订后重新申请。新会话由用户指定入口。应用层约束依赖稳定的会话标识和真实用户授权，拥有原始目录读取权限的进程仍能直接读取文件。需要物理隔离时只交付已核对的子树包。

## 从旧版接入

```sh
python3 -B scripts/ledger.py --source A --root ./新账本 接入 SPI --legacy ./旧账本
python3 -B scripts/ledger.py --source A 查看 SPI --archive ledger.json --save-as ./旧账本原始备份.json
```

转换会校验旧数据，保留原 P 编号、旧版原始 ledger.json、说明、任务和分歧，按旧对话的各个当前头建立待归类节点。原文证据目录 evidence/ 不参与成品整合。旧版完整历史可从归档取回。旧版的文件和上下文可能已跨对话继承，导出前先核对。旧格式没有授权树，不从引用推断父子关系。

继续原样操作 1.x 时使用[兼容说明](references/legacy.md)及[旧格式](references/format.md)。1.x 的整包同步、正式快照、HTML 总览和历史恢复保留旧版操作语义。两种格式使用独立目录。
