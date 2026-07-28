# alibaba-chat-export

提取 / 导出**阿里国际站 TM（阿里旺旺 · OneTalk）聊天记录**到本地的小工具。
全量历史（**不受后台 30 天可见墙限制**）、增量合并去重、可挂机定时备份。

它是一个 **Claude Code Skill**，同时也是一个可以直接在终端跑的零依赖 Python CLI。

---

## 它能做什么

| 命令 | 作用 | 读/写 |
|---|---|---|
| `tm.py list` | 拉会话列表（谁、哪国、未读、最后一条谁发的） | 👁 只读 |
| `tm.py read <会话id>` | 读某会话消息全文（全量历史）；`--day 2026-05-30` 只取某天 | 👁 只读 |
| `tm.py stale --days 30` | 筛「买家发了话、我们 N 天没回」的客户 | 👁 只读 |
| `tm.py subaccounts` | 列同店子账号（aliId / 姓名 / 是否 admin） | 👁 只读 |
| **`tm.py dump`** | **全店会话+消息批量归档到本地**（核心）；`--self <子账号aliId>` 拉子账号 | 👁 只读 |
| `tm.py send` | 给买家发消息 | ✏️ 写·需 `--yes` + 人工确认 |

---

## 前提（缺一不可）

1. **Accio Desktop 正在运行**，且已登录你要导出的那个店铺。
   工具会自动读 `~/.accio/accounts/*/.accio/runtime/gateway-cli.json` 拿到本地网关地址和鉴权——**你不用填任何 token / 密码**。
2. **Python 3**（macOS 自带的就行，不用 `pip install` 任何东西）。
3. 目前只在 **macOS** 上验证过。

> 读的是**你自己账号**的聊天数据，走 Accio 官方 IM 网关，**不消耗 Accio 的 AI 额度 / i豆**。

---

## 安装

### 方式 A：作为 Claude Code Skill（推荐）

克隆到你的 skills 目录，之后在 Claude Code 里直接说「导出阿里聊天记录 / dump 全店会话」就会触发：

```bash
git clone https://github.com/WenjianGe/alibaba-chat-export.git \
  ~/.claude/skills/alibaba-chat-export
```

### 方式 B：直接当命令行工具用

```bash
git clone https://github.com/WenjianGe/alibaba-chat-export.git
cd alibaba-chat-export
```

---

## 快速上手

```bash
cd ~/.claude/skills/alibaba-chat-export   # 或你 clone 的目录

# 看看有哪些会话
python3 tm.py list

# ★ 一把梭：全店聊天记录导出到本地
python3 tm.py dump

# 谁还没回？（跟进用）
python3 tm.py stale --days 30

# 读某个会话的完整对话
python3 tm.py read <conversationId>
```

### 子账号：管理员不用切号就能拉

一个店有多个子账号（管理员 + 若干销售）。**管理员身份登录时**，直接拉任意同店子账号的会话，不用去 Accio Desktop 切号：

```bash
python3 tm.py subaccounts              # 列出同店子账号，拿到 aliId
python3 tm.py dump --self <子账号aliId>  # 归档该子账号，落到 tm归档/<子账号aliId>/
```

导出结果默认落在 `tm归档/<本店aliId>/`：
- `index.json` —— 汇总索引（每个会话的消息数、首末时间、对应文件）
- `<会话id>.json` —— 每个会话一份，`messages[]` 里是全文（时间 / 谁发的 / 是否我方 / 正文）

### 挂机定时增量备份

```bash
# 后台每 5 分钟 dump 一次，连跑 1 小时；带锁防叠加，进度写 loop.log
nohup bash tm_loop.sh 3600 300 >/dev/null 2>&1 &
tail -f loop.log
```
在 Accio Desktop 里切店，下一轮会自动跟随当前登录店，各店分子目录归档、互不覆盖。

---

## 发消息（写操作，谨慎）

```bash
python3 tm.py send --to <买家aliId> --content "你好，关于……" --yes
```
- 必须带 `--yes`，**内容请先自己确认再发**，别拿它群发。
- 是否送达以**回读到正文**为准（工具会自动回读，读不到会报「按未送达处理」）——messageID 回执不代表对方能看到。

---

## 排错

| 现象 | 处理 |
|---|---|
| **抓到会话列表、却抓不到聊天记录（每个会话 0 条）** | v1 初版 bug（`timeRange` 接口参数被错误包裹），**已修复**。`cd ~/.claude/skills/alibaba-chat-export && git pull` 更新即可。这不是 32 天限制——`timeRange` 实测可一次拉回 200+ 天历史。 |
| `✗ 找不到 gateway-cli.json` | Accio Desktop 没开 → 打开并登录目标店 |
| `✗ 无法从会话列表推断本店 aliId` | 当前登录店没有任何会话，或没登录 → 确认切到有客户的店 |
| dump 里某会话 `✗` | 该会话的错误会记进 `index.json` 的 `errors[]`，不影响其它；重跑一次通常自愈 |

---

## ⚠️ 数据安全

导出的是**真实客户聊天记录**，属敏感数据：
- `tm归档/` 已被 `.gitignore` 排除，**不要提交进任何仓库、不要外发**。
- 本仓库里**只有工具代码，没有任何聊天数据或凭证**。

---

## 原理（给好奇的人）

`tm.py` 通过 Accio Desktop 暴露的本地 MCP 网关（`/mcp/proxy`）调用阿里官方 IM 接口
（`query_recent_conversation` / `query_conversation_msg_timeRange` / `send_msg`，域 `icbu`）。
`dump` 靠 `nextPointTimeStamp` 逐页向更早翻，把整段历史翻到头，再和已有归档增量合并去重。
纯标准库实现，无第三方依赖。
