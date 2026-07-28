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
        # ⚠ 不同接口的参数包裹方式不一样（2026-07-27 实测踩坑）：
        #   - query_conversation_msg_timeRange 要【扁平】传参，包 request 会
        #     报「缺少必填参数 conversationId/domain/...」→ 被当空消息 → 抓不到聊天记录！
        #   - 其它 query_（如 query_recent_conversation / query_conversation_msg）
        #     要包 request（否则 INVALID_PARAMS: 缺少必填参数 request）。
        if name == "query_conversation_msg_timeRange":
            args = arguments                     # 扁平，别包 request
        elif name.startswith("query_"):
            args = {"request": arguments}
        # send_msg 由调用方构造 sendRequest，已含 key，不进本分支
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

def pull_conversations(count=50, pages=5, self_id=None):
    # self_id: 主账号可传同店子账号 aliId，拉该子账号名下的会话（2026-07-29 实测可用）
    convs, cursor = [], None
    for _ in range(pages):
        args = {"count": count}
        if self_id:
            args["selfAliId"] = self_id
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
    # 2026-07-27 实测：latestMessage 只剩 sendTime(epoch ms)，timestamp/senderAliId 没了。
    # 先按 sendTime 筛出 ≥N 天没动静的会话，再逐个读会话尾部一条消息判断谁最后发话
    # （读尾部走全量 timeRange，候选多时会慢，但这是唯一可靠来源）。
    cands = []
    for c in convs:
        lm = c.get("latestMessage") or {}
        ts = lm.get("sendTime") or lm.get("timestamp") or 0
        if not ts:
            continue
        days = (now - ts) / 86400000
        if days >= a.days:
            cands.append((days, c))
    rows = []
    for i, (days, c) in enumerate(cands, 1):
        cid = c.get("conversationId")
        print(f"[{i}/{len(cands)}] 核对最后发话方 {c.get('contactName')}…", file=sys.stderr)
        sender = (c.get("latestMessage") or {}).get("senderAliId")  # 旧字段，还在就直接用
        if sender is None:
            msgs = read_range(cid, self_id)
            sender = msgs[-1].get("senderAliId") if msgs else None
            time.sleep(0.3)
        if sender is not None and sender != self_id:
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
    返回按时间升序去重的消息列表。

    ⚠ 接口不认窄时间窗（2026-07-27 实测）：startTime/endTime 传某一天的区间会返回空
    messages（某会话 6-02 实有 23 条，窄窗查 0 条；3650 天全量窗口正常）。
    所以别给本函数传"某一天"的 start/end 想按天取数——那样拿到的空不是真空。
    按天取数用 read_day()：全量拉取后本地过滤。"""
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

def read_day(conv_id, self_id, day_str):
    """按天取数：接口不认窄时间窗（见 read_range 注释），唯一正确姿势=全量拉取后本地过滤。
    day_str 形如 '2026-06-02'（本机时区）。"""
    t0 = time.mktime(time.strptime(day_str, "%Y-%m-%d")) * 1000
    t1 = t0 + MS_DAY
    return [m for m in read_range(conv_id, self_id)
            if t0 <= (m.get("timestamp") or m.get("sendTime") or 0) < t1]

def read_msgs(conv_id, self_id, count=20):
    """近期正文（读最新一批），走 timeRange 全量后取尾部 count 条。"""
    msgs = read_range(conv_id, self_id)
    return msgs[-count:] if count else msgs

def cmd_read(a):
    self_id = a.self or detect_self(pull_conversations(20, 1))
    if a.day:
        msgs = read_day(a.conversationId, self_id, a.day)
    else:
        msgs = read_msgs(a.conversationId, self_id, a.count)
    for m in msgs:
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

def _dump_sanity_check(convs, self_id, out_dir, tries=3):
    """网关偶发对整个进程持续返回 success=true 但 messages=[]（2026-07-27 实测：
    一次 dump 385 个会话全部 msgs=0，同时另一进程读同一会话能拿到 71 条）。
    开跑前先对一个已知有消息的会话读一次：读到空就重试，仍空则中止报错，
    避免静默写出全空归档误导后续增量合并。"""
    cand = None
    idx = os.path.join(out_dir, "index.json")
    if os.path.exists(idx):  # 优先用上次归档里确认有消息的会话
        try:
            for e in (json.load(open(idx)) or {}).get("conversations") or []:
                if e.get("msgCount"):
                    cand = e.get("conversationId"); break
        except Exception:
            pass
    # 首跑没有旧归档可参照（latestMessage 现在也不带 content，没法从列表判断）：
    # 直接探读最近 3 个会话，任一有正文即通过——最近的会话几乎不可能全是空历史。
    cands = [cand] if cand else [c.get("conversationId") for c in convs[:3]]
    for i in range(tries):
        for cid in cands:
            if read_range(cid, self_id):
                print(f"✓ sanity check 通过（会话 {cid} 读到正文）", file=sys.stderr)
                return
        print(f"⚠ sanity check 全部读空（{i + 1}/{tries}），10s 后重试…", file=sys.stderr)
        time.sleep(10)
    sys.exit(f"✗ sanity check 失败：{cands} 连续 {tries} 轮全部读空 —— "
             "网关对本进程处于『全空返回』坏状态，中止 dump。重启 Accio Desktop 或换个进程再跑。")

def cmd_subaccounts(a):
    """列同店子账号（管理员身份可见）。把这里的 aliId 填给 dump/read/send 的 --self 即可拉该子账号。"""
    r = call("subaccount_query", {})
    subs = (r.get("data") if isinstance(r, dict) else r) or []
    for s in subs:
        tag = ("admin" if s.get("admin") else "sub") + ("·当前登录" if s.get("self") else "")
        print(f"{s.get('aliId')}\t{(str(s.get('firstName') or '') + ' ' + str(s.get('lastName') or '')).strip()}\t{tag}")
    print(f"# {len(subs)} 个子账号；拉某个：python3 tm.py dump --self <aliId>", file=sys.stderr)

def cmd_dump(a):
    t0 = time.time()
    convs = pull_conversations(50, 100, self_id=a.self)
    if a.max_conv:
        convs = convs[:a.max_conv]
    self_id = a.self or detect_self(convs)
    try:  # 供 tm_loop.sh 打印「当前登录店」标签用；失败无碍
        open("/tmp/tm_self_id", "w").write(str(self_id))
    except Exception:
        pass
    out_dir = a.out or os.path.join(os.path.dirname(os.path.abspath(__file__)), "tm归档", str(self_id))
    os.makedirs(out_dir, exist_ok=True)
    _dump_sanity_check(convs, self_id, out_dir)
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

def _find_obj_arrays(obj, path="返回"):
    """递归找返回里所有『对象数组』（可能装消息的地方），报告路径/长度/元素字段名。"""
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out += _find_obj_arrays(v, f"{path}.{k}")
    elif isinstance(obj, list):
        if obj and isinstance(obj[0], dict):
            out.append((path, len(obj), sorted(obj[0].keys())[:10]))
        for i, v in enumerate(obj[:1]):
            out += _find_obj_arrays(v, f"{path}[{i}]")
    return out

def cmd_probe(a):
    """自诊断：为什么『抓到会话列表、抓不到聊天记录』。把真实返回结构打出来。"""
    print("===== 阿里聊天记录抓取 · 自诊断 probe =====")
    convs = pull_conversations(20, 1)
    print(f"[1] 会话列表：{len(convs)} 个会话  (query_recent_conversation)")
    if not convs:
        print("    ✗ 列表为空 → 当前登录店没有任何会话，或没登录目标店。到此为止。")
        return
    for c in convs[:3]:
        lm = c.get("latestMessage") or {}
        print(f"    样本 conv={c.get('conversationId')}  contactAliId={c.get('contactAliId')}"
              f"  name={c.get('contactName')}  列表里最后一条有正文={bool(lm.get('content'))}")
    try:
        self_id = detect_self(convs)
        print(f"[2] 从会话ID推断本店 selfAliId = {self_id}")
    except SystemExit:
        print("    ✗ detect_self 失败：conversationId 不是预期的 a-b#xxx 两段格式。")
        print("      → 把上面几行『样本 conv=…』发回来，这就是根因（ID 格式变了）。")
        return
    cid = convs[0].get("conversationId")
    now = int(time.time() * 1000)
    base = {"conversationId": cid, "domain": "icbu",
            "startTime": now - 3650 * MS_DAY, "endTime": now + 60000}
    variants = [("带 selfAliId=推断值", {**base, "selfAliId": str(self_id)}),
                ("不带 selfAliId", dict(base))]
    for label, args in variants:
        print(f"\n[3] query_conversation_msg_timeRange · {label}")
        try:
            raw = call("query_conversation_msg_timeRange", args)
        except (SystemExit, Exception) as e:
            print(f"    ✗ 接口报错/中断: {str(e)[:300]}")
            continue
        arrs = _find_obj_arrays(raw)
        hit = [(p, n, k) for p, n, k in arrs if n > 0]
        if hit:
            for p, n, k in hit:
                print(f"    → 找到对象数组: {p}  长度={n}  元素字段={k}")
            print("      （若长度>0 但字段名不是 messages/含 content，就是字段名对不上——把这行发我，一改就通）")
        else:
            print("    → 返回里没有任何非空对象数组（大概率 selfAliId 不对，或该店此会话确实无历史）")
        print(f"    原始返回(前900字): {json.dumps(raw, ensure_ascii=False)[:900]}")
    print("\n===== 把以上完整输出复制发回来即可定位 =====")

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list");  s.add_argument("--count", type=int, default=50); s.add_argument("--pages", type=int, default=5); s.set_defaults(f=cmd_list)
    s = sub.add_parser("stale"); s.add_argument("--days", type=float, default=30); s.add_argument("--count", type=int, default=50); s.add_argument("--pages", type=int, default=5); s.set_defaults(f=cmd_stale)
    s = sub.add_parser("read");  s.add_argument("conversationId"); s.add_argument("--count", type=int, default=20); s.add_argument("--day", help="按天取数 YYYY-MM-DD（全量拉取后本地过滤，接口不认窄时间窗）"); s.add_argument("--self", type=int); s.set_defaults(f=cmd_read)
    s = sub.add_parser("dump");  s.add_argument("--out"); s.add_argument("--max-conv", type=int); s.add_argument("--self", type=int, help="同店子账号 aliId（主账号可拉子账号会话，见 subaccounts）"); s.set_defaults(f=cmd_dump)
    s = sub.add_parser("subaccounts"); s.set_defaults(f=cmd_subaccounts)
    s = sub.add_parser("probe"); s.set_defaults(f=cmd_probe)
    s = sub.add_parser("send");  s.add_argument("--to", type=int, required=True); s.add_argument("--content", required=True); s.add_argument("--conv"); s.add_argument("--self", type=int); s.add_argument("--yes", action="store_true"); s.set_defaults(f=cmd_send)
    a = p.parse_args(); a.f(a)

if __name__ == "__main__":
    main()
