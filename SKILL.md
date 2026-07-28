---
name: alibaba-chat-export
description: 提取/导出阿里国际站 TM（阿里旺旺 / OneTalk）聊天记录到本地。走 Accio Desktop 本地网关（/mcp/proxy），全量历史无 30 天墙，增量合并去重落盘。只读命令：list（会话列表）/ read（读某会话全文，支持 --day 按天导出）/ stale（筛 N 天没回的买家）/ subaccounts（列同店子账号）/ dump（全店会话+消息批量归档，支持 --self 拉子账号）；另含 send（发消息·写操作·需人工确认）。当用户说"导出聊天记录""拉阿里聊天""备份旺旺对话""抓取买家消息""哪些买家没回我""dump 聊天""归档全店会话""阿里 TM 记录""OneTalk 导出""batch export chat""拉子账号记录""不切号拉子账号""某个销售/子账号的会话""按某天导出聊天"时触发。前提：Accio Desktop 开着并已登录目标店铺（拉子账号需当前登录的是管理员账号）。
---

# 阿里国际站 TM 聊天记录提取

把阿里国际站买家会话（TM / 阿里旺旺 / OneTalk）**全量拉到本地**——含每条会话的完整历史（不受后台 30 天可见墙限制），增量合并去重落盘，可挂机定时备份。

核心工具是一个零依赖的 Python CLI（`tm.py`，只用标准库）。它通过 **Accio Desktop 本地网关**（`/mcp/proxy`，`icbu-im-server`）调阿里官方 IM 接口——**读的是你自己账号的数据，不消耗 Accio AI 额度 / i豆**。

---

## 前提（缺一不可）

1. **Accio Desktop 正在运行**，且已登录目标店铺。
   - 工具自动读取 `~/.accio/accounts/*/.accio/runtime/gateway-cli.json` 拿网关地址+鉴权，**不需要你填任何 token**。
   - 关着 Desktop = 报错 `找不到 gateway-cli.json`。
   - 换店：在 Accio Desktop 内切账号即可，工具下一次调用自动跟随当前登录店。
2. **Python 3**（macOS 自带的 `/usr/bin/python3` 即可，无需 pip 安装任何包）。

> 当前只在 macOS 验证过（Accio Desktop 的运行时路径是 mac 布局）。

---

## 只读命令（拉数据/诊断，直接跑）

先 `cd` 到本 skill 目录，再调 `tm.py`：

```bash
# 1) 会话列表（谁、哪国、未读几条、最后一条谁发的）
python3 tm.py list [--count 50] [--pages 5]

# 2) 读某个会话的消息全文（走全量历史，无 30 天墙）
python3 tm.py read <conversationId> [--count 20]
#    只要某一天：--day（全量拉后本地按天过滤——接口不认窄时间窗，见下）
python3 tm.py read <conversationId> --day 2026-05-30

# 3) 筛「买家最后发话、我们 N 天没回」的客户 —— 跟进用
python3 tm.py stale [--days 30]

# 4) 列同店子账号（拿 aliId 给 --self 用）
python3 tm.py subaccounts

# 5) ★核心★ 全店会话+消息批量归档到本地（增量合并去重）
python3 tm.py dump [--out 归档目录] [--max-conv N]
#    拉某个子账号（不用切号，见「子账号」节）：
python3 tm.py dump --self <子账号aliId>
```

**`dump` 是这个 skill 的主力**。它会：
- 拉全店所有会话（分页翻到底）；
- 每个会话翻完整历史（`query_conversation_msg_timeRange`，一把梭近 10 年）；
- 与上次归档**增量合并**、按 `(时间, 发送方, 正文)` 去重、按时间升序；
- 每会话一个 JSON（精简字段：时间/发送方/是否我方/正文），外加一个 `index.json` 汇总（每会话消息数、首末时间、对应文件）。
- 默认落到 `tm归档/<本店aliId>/`，多店互不覆盖。

产出结构：
```
tm归档/<selfAliId>/
├── index.json                 # 汇总索引（会话清单 + 计数 + 时间跨度）
└── <conversationId>.json      # 每会话一份，含 messages[] 全文
```

### 挂机定时备份

```bash
# 后台每 5 分钟 dump 一次，跑 1 小时；带锁防叠加，进度写 loop.log
nohup bash tm_loop.sh 3600 300 >/dev/null 2>&1 &
tail -f loop.log
```
在 Accio Desktop 里切店，下一轮自动跟随当前登录店归档（各店分子目录）。

---

## 子账号：管理员不用切号，直接拉子账号的聊天记录

一个店常有多个子账号（1 个管理员 + 若干销售）。**用管理员（admin）身份登录，就能拉同店任意子账号的会话**，不用去 Accio Desktop 一个个切号（2026-07-29 实测）：

```bash
# 先看同店有哪些子账号（aliId / 姓名 / 是否 admin / 是否当前登录）
python3 tm.py subaccounts

# 拉某个子账号的全部会话 —— --self 填该子账号 aliId
python3 tm.py dump --self <子账号aliId>
#   归档落到 tm归档/<子账号aliId>/，与主账号、其它子账号互不覆盖
```

原理：`query_recent_conversation` / `query_conversation_msg_timeRange` 的 `selfAliId` 参数直接填子账号 aliId，管理员权限即可读（网关工具 `subaccount_query` 列出同店子账号）。前提是**当前登录的是管理员账号**（子账号登录只能看自己）。`read --day`、`read --count` 同样支持 `--self`。

> **dump 的 sanity check**：开跑前先读一个已知有消息的会话，读到空就重试、连续读空就**中止**——网关偶发对整个进程持续返回「全空」坏状态（一次 385 会话全 0 条，同时另一进程读同一会话有 71 条）。中止是为了不让空归档静默覆盖已有好数据。遇到中止：重启 Accio Desktop 或换个进程重跑。

---

## send —— 写操作，先确认再发

`tm.py` 也能发消息，但这是**写操作**，护栏如下（照做，别省）：

```bash
python3 tm.py send --to <买家aliId> --content "..." [--conv <conversationId>] --yes
```

- **必须带 `--yes`**；发送前**内容要经人确认**，绝不自动群发。
- `receiverAliID` 自动带上**买家+卖家双方**——只传买家 = 假成功单边消息（回执齐全但对方永远看不见，实测大坑）。工具已处理，别自己改。
- 验证送达的**唯一标准 = 回读会话看到正文**。工具 send 后自动回读，读不到会 `exit 2` 并明说「按未送达处理」。messageID 回执**不算数**。

> 这个 skill 的定位是**提取**。日常用 list/read/stale/dump 就够了；send 仅在明确要回复买家、且内容已确认时才用。

---

## 排错

| 现象 | 原因 / 处理 |
|---|---|
| **抓到会话列表、但抓不到聊天记录（每个会话 0 条）** | v1 初版 bug：`call()` 误把 `query_conversation_msg_timeRange` 的参数包进了 `request`，接口静默返空（并非 32 天限制——timeRange 无 30/32 天墙，实测可拉 264 天历史）。**已修复，`git pull` 更新即可**；原理见 `tm.py` 里 `call()` 注释。 |
| `找不到 gateway-cli.json` | Accio Desktop 没开 → 打开并登录目标店 |
| `无法从会话列表推断本店 aliId` | 当前店没有任何会话，或未登录 → 确认 Desktop 已登录有客户的店 |
| dump 某会话 `✗ ...` | 单会话拉取报错会记进 `index.json` 的 `errors[]`，不阻断整体；重跑一次通常自愈 |
| 消息拉不全 | `dump` 已翻全量历史；若怀疑漏，`read <conv>` 单独复核该会话 |

---

## 数据边界（重要）

- 导出的是**真实客户聊天记录**，属敏感数据。归档目录（`tm归档/`）已被 `.gitignore` 排除，**不要把它提交到任何仓库或外发**。
- 本工具读的是**你自己店铺**的会话：管理员可读同店子账号（在自己店铺权限内，见「子账号」节），但不跨到你无权访问的其它店铺/账号。
- 子账号归档同样是真实客户对话，`tm归档/` 全目录已被 `.gitignore` 排除。
