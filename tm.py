#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tm.py — 阿里国际站 TM 消息 CLI（走 Accio Desktop 网关 /mcp/proxy，绕开 workctl 残缺 spec）

子命令：
  ./tm.py list   [--count 50] [--pages 5]          # 拉会话列表（只读）
  ./tm.py stale  [--days 30]                        # 筛「买家最后发话、我们 N 天没回」的客户（只读）
  ./tm.py read   <conversationId> [--count 20]      # 读某会话消息（只读；走 timeRange 全量历史，无30天墙）
  ./tm.py send   --to <买家aliId> --content "..." [--conv <conversationId>] --yes   # 发消息（写！）
  ./tm.py dump   [--out DIR] [--max-conv N]         # 全店会话+消息落盘归档（只读；增量合并去重）

铁律（写在这免得下个 agent 再踩）：
  1. send 必须带 --yes，且发送前内容必须过 wassi 确认（章程写操作护栏）。
  2. receiverAliID 自动带上【买家+卖家】双方 —— 只传买家 = 假成功单边消息，
     success=true + messageID 回执齐全但卖家侧永远看不见（2026-07-21 实测大坑）。
  3. 验证发送成功的唯一标准 = 回读会话看到正文；本脚本 send 后自动回读，
     回读不到会 exit 2 并明说。messageID 回执不算数。
  4. 前提：Accio Desktop 在跑且登录目标店铺（换店在 Desktop 切账号）。
  5. 不消耗 Accio AI 额度/i豆：send_msg/query_* 是普通 IM 工具（icbu-im-server），
     不是 AI_BE 计费的模型调用；实测多次发送/查询无任何计费拦截。
"""
import json, os, sys, time, base64, glob, argparse, urllib.request

def _gateway():
    cands = glob.glob(os.path.expanduser("~/.accio/accounts/*/.accio/runtime/gateway-cli.json"))
    if not cands:
        sys.exit("✗ 找不到 gateway-cli.json —— Accio Desktop 没在跑？")
    return json.load(open(max(cands, key=os.path.getmtime)))

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 绕系统代理

def call(name, arguments, timeout=60):
    """调用 Accio MCP 工具。

    2026-07 起 query_recent_conversation 等要求 arguments 包一层 request；
    send_msg 用 sendRequest。这里自动兼容：若入参已有 request/sendRequest 则原样；
    否则对 query_* / 读类接口包 request。
    """
    gw = _gateway()
    url = gw["url"].rstrip("/") + "/mcp/proxy"
    auth = base64.b64encode(f"{gw['username']}:{gw['password']}".encode()).decode()
    args = arguments
    if not any(k in arguments for k in ("request", "sendRequest")):
        # list/read 类：包 request（缺则 INVALID_PARAMS: 缺少必填参数 request）
        if name.startswith("query_") or name in ("send_msg",):
            if name == "send_msg":
                # send 路径调用方已构造 sendRequest 时不进这里
                pass
            else:
                args = {"request": arguments}
    req = urllib.request.Request(url, data=json.dumps({"name": name, "arguments": args}).encode(),
                                 method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Basic " + auth})
    out = json.loads(_OPENER.open(req, timeout=timeout).read())
    if not out.get("success"):
        sys.exit(f"✗ 网关调用失败: {json.dumps(out, ensure_ascii=False)[:400]}")
    # 兼容 content 文本 JSON / isError
    content = (out.get("data") or {}).get("content") or []
    if content and content[0].get("type") == "text":
        text = content[0].get("text") or ""
        if text.startswith("Unknown tool") or (out.get("data") or {}).get("isError"):
            sys.exit(f"✗ 工具错误: {text[:400]}")
        try:
            return json.loads(text)
        except Exception:
            return {"_text": text}
    return out

def pull_conversations(count=50, pages=5):
    convs, cursor = [], None
    for _ in range(pages):
        args = {"count": count}
        if cursor:
            args["limitTimeStamp"] = cursor
        d = call("query_recent_conversation", args)
        data = d.get("data") or {}
        convs += data.get("conversations") or []
        cursor = data.get("nextTimeStamp")
        if not data.get("hasMore") or not cursor:
            break
    # 去重（分页游标会重叠）
    seen, uniq = set(), []
    for c in convs:
        k = c.get("conversationId")
        if k not in seen:
            seen.add(k); uniq.append(c)
    return uniq

def detect_self(convs):
    """conversationId 形如 a-b#11011，self = 两段里不等于 contactAliId 的那个。"""
    for c in convs:
        cid, contact = c.get("conversationId") or "", str(c.get("contactAliId"))
        parts = cid.split("#")[0].split("-")
        if len(parts) == 2 and contact in parts:
            return int(parts[0] if parts[1] == contact else parts[1])
    sys.exit("✗ 无法从会话列表推断本店 aliId")

def cmd_list(a):
    convs = pull_conversations(a.count, a.pages)
    for c in convs:
        lm = c.get("latestMessage") or {}
        print(f"{c.get('conversationId')}\t{c.get('contactName')}\taliId={c.get('contactAliId')}"
              f"\t{c.get('contactCountry')}/L{c.get('contactLevel')}\tunread={c.get('unreadMessageCount')}"
              f"\tlast={lm.get('sendTime')}\tsender={lm.get('senderAliId')}")
    print(f"# total {len(convs)}", file=sys.stderr)

def cmd_stale(a):
    convs = pull_conversations(a.count, a.pages)
    self_id = detect_self(convs)
    now = time.time() * 1000
    rows = []
    for c in convs:
        lm = c.get("latestMessage") or {}
        ts = lm.get("timestamp") or 0
        if not ts:
            continue
        days = (now - ts) / 86400000
        if days >= a.days and lm.get("senderAliId") != self_id:
            rows.append((days, c))
    rows.sort(key=lambda r: r[0])
    for days, c in rows:
        print(f"{days:6.1f}d\t{c.get('contactName')}\taliId={c.get('contactAliId')}"
              f"\t{c.get('contactCountry')}/L{c.get('contactLevel')}\tconv={c.get('conversationId')}")
    print(f"# self={self_id}  {len(rows)} 个买家最后发话且 ≥{a.days} 天未回", file=sys.stderr)

MS_DAY = 86400000

def _dedup_sort(msgs):
    """按 (timestamp, senderAliId, content) 去重 + 时间升序。"""
    seen, uniq = set(), []
    for m in msgs:
        k = (m.get("timestamp"), m.get("senderAliId"), str(m.get("content")))
        if k not in seen:
            seen.add(k); uniq.append(m)
    uniq.sort(key=lambda m: m.get("timestamp") or 0)
    return uniq

def read_range(conv_id, self_id, start_ms=None, end_ms=None, max_pages=500, pause=0.3):
    """全量历史读正文 —— query_conversation_msg_timeRange（无30天墙，flat envelope）。
    startTime 默认 now-3650天、endTime 默认 now，一把梭；大会话用 nextPointTimeStamp 向更早翻。
    返回按时间升序去重的消息列表。"""
    now = int(time.time() * 1000)
    start = start_ms if start_ms is not None else now - 3650 * MS_DAY
    end = end_ms if end_ms is not None else now + 60000
    msgs = []
    for _ in range(max_pages):
        d = call("query_conversation_msg_timeRange", {
            "conversationId": conv_id, "domain": "icbu",
            "startTime": start, "endTime": end, "selfAliId": str(self_id)})
        data = d.get("data") or d          # 兼容 flat / 包 data 两种返回
        batch = data.get("messages") or []
        if not batch:
            break
        msgs += batch
        nxt = data.get("nextPointTimeStamp")
        if not data.get("hasMore") or not nxt or nxt >= end:
            break
        end = nxt                          # 继续向更早翻
        time.sleep(pause)
    return _dedup_sort(msgs)

def read_msgs(conv_id, self_id, count=20):
    """近期正文（读最新一批），走 timeRange 全量后取尾部 count 条。"""
    msgs = read_range(conv_id, self_id)
    return msgs[-count:] if count else msgs

def cmd_read(a):
    self_id = a.self or detect_self(pull_conversations(20, 1))
    for m in read_msgs(a.conversationId, self_id, a.count):
        who = "我们" if m.get("senderAliId") == self_id else "对方"
        print(f"{m.get('sendTime') or m.get('timestamp')}\t{who}\t{str(m.get('content'))[:300]}")

def cmd_send(a):
    if not a.yes:
        sys.exit("✗ send 是写操作：内容过 wassi 确认后加 --yes 再跑")
    convs = pull_conversations(20, 1)
    self_id = a.self or detect_self(convs)
    conv = a.conv
    if not conv:  # 未给会话 id 时留空=自动建会话
        for c in convs:
            if c.get("contactAliId") == a.to:
                conv = c.get("conversationId"); break
    req = {"chatTypeEnum": "SINGLE", "messageType": "CUSTOMER_TEXT",
           "content": a.content,
           "receiverAliID": [a.to, self_id]}          # ← 双边！只传买家=假成功
    if conv:
        req["conversationID"] = conv
    r = call("send_msg", {"sendRequest": req})
    if not r.get("success"):
        sys.exit(f"✗ 发送失败: {json.dumps(r, ensure_ascii=False)[:300]}")
    msg_id = (r.get("data") or {}).get("messageID")
    # 回读验证（唯一可信标准）
    time.sleep(6)
    probe = a.content[:60]
    conv_id = conv or (r.get("data") or {}).get("businessID", "")
    landed = any(probe in str(m.get("content"))
                 for m in read_msgs(conv_id, self_id, 5)) if conv_id else False
    if landed:
        print(f"✓ 已发送并回读确认  messageID={msg_id}  conv={conv_id}")
    else:
        print(f"⚠ 回执 messageID={msg_id} 但回读未见正文——按未送达处理，勿重复轰炸，人工去 OneTalk 核对")
        sys.exit(2)

def _safe_name(s):
    return "".join(ch if ch.isalnum() or ch in "-_#." else "_" for ch in str(s))

def pull_all_msgs(conv_id, self_id):
    """把一个会话的全量历史翻到头（query_conversation_msg_timeRange，无30天墙）。
    返回按时间升序去重的消息列表。"""
    return read_range(conv_id, self_id)

def cmd_dump(a):
    t0 = time.time()
    convs = pull_conversations(50, 100)
    if a.max_conv:
        convs = convs[:a.max_conv]
    self_id = detect_self(convs)
    try:  # 供 tm_loop.sh 打印「当前登录店」标签用；失败无碍
        open("/tmp/tm_self_id", "w").write(str(self_id))
    except Exception:
        pass
    out_dir = a.out or os.path.join(os.path.dirname(os.path.abspath(__file__)), "tm归档", str(self_id))
    os.makedirs(out_dir, exist_ok=True)
    index_path = os.path.join(out_dir, "index.json")
    index = {"selfAliId": self_id, "updatedAt": None, "conversations": [], "errors": []}
    total_msgs, with_msgs = 0, 0
    for i, c in enumerate(convs, 1):
        cid = c.get("conversationId")
        fpath = os.path.join(out_dir, _safe_name(cid) + ".json")
        try:
            new = pull_all_msgs(cid, self_id)
            # 增量合并：读旧文件按 (timestamp, senderAliId, content) 去重
            old = []
            if os.path.exists(fpath):
                try:
                    old = (json.load(open(fpath)) or {}).get("messages") or []
                except Exception:
                    old = []
            seen, merged = set(), []
            for m in old + new:
                k = (m.get("timestamp"), m.get("senderAliId"), str(m.get("content")))
                if k not in seen:
                    seen.add(k); merged.append(m)
            merged.sort(key=lambda m: m.get("timestamp") or 0)
            slim = [{"timestamp": m.get("timestamp"), "sendTime": m.get("sendTime"),
                     "senderAliId": m.get("senderAliId"),
                     "fromUs": m.get("senderAliId") == self_id,
                     "content": m.get("content")} for m in merged]
            doc = {"conversationId": cid, "contactName": c.get("contactName"),
                   "contactAliId": c.get("contactAliId"), "contactCountry": c.get("contactCountry"),
                   "contactLevel": c.get("contactLevel"), "selfAliId": self_id,
                   "dumpedAt": int(time.time() * 1000), "messages": slim}
            json.dump(doc, open(fpath, "w"), ensure_ascii=False, indent=1)
            ts_list = [m["timestamp"] for m in slim if m.get("timestamp")]
            index["conversations"].append({
                "conversationId": cid, "contactName": c.get("contactName"),
                "contactAliId": c.get("contactAliId"), "contactCountry": c.get("contactCountry"),
                "contactLevel": c.get("contactLevel"), "msgCount": len(slim),
                "firstTs": min(ts_list) if ts_list else None,
                "lastTs": max(ts_list) if ts_list else None,
                "file": os.path.basename(fpath)})
            total_msgs += len(slim)
            if slim:
                with_msgs += 1
            print(f"[{i}/{len(convs)}] {c.get('contactName')}  msgs={len(slim)}", file=sys.stderr)
        except SystemExit:
            raise
        except Exception as e:
            index["errors"].append({"conversationId": cid, "contactName": c.get("contactName"),
                                    "error": str(e)[:200]})
            print(f"[{i}/{len(convs)}] ✗ {c.get('contactName')}  {e}", file=sys.stderr)
        time.sleep(0.4)
    index["updatedAt"] = int(time.time() * 1000)
    json.dump(index, open(index_path, "w"), ensure_ascii=False, indent=1)
    print(f"✓ dump 完成: {len(convs)} 会话 / {with_msgs} 有正文 / {total_msgs} 条消息 / "
          f"{len(index['errors'])} 错误 / {time.time()-t0:.0f}s → {out_dir}")

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list");  s.add_argument("--count", type=int, default=50); s.add_argument("--pages", type=int, default=5); s.set_defaults(f=cmd_list)
    s = sub.add_parser("stale"); s.add_argument("--days", type=float, default=30); s.add_argument("--count", type=int, default=50); s.add_argument("--pages", type=int, default=5); s.set_defaults(f=cmd_stale)
    s = sub.add_parser("read");  s.add_argument("conversationId"); s.add_argument("--count", type=int, default=20); s.add_argument("--self", type=int); s.set_defaults(f=cmd_read)
    s = sub.add_parser("dump");  s.add_argument("--out"); s.add_argument("--max-conv", type=int); s.set_defaults(f=cmd_dump)
    s = sub.add_parser("send");  s.add_argument("--to", type=int, required=True); s.add_argument("--content", required=True); s.add_argument("--conv"); s.add_argument("--self", type=int); s.add_argument("--yes", action="store_true"); s.set_defaults(f=cmd_send)
    a = p.parse_args(); a.f(a)

if __name__ == "__main__":
    main()
