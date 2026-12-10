"""多轮会话（session.py）的回归测试。

背景：项目原来每题都从 [system, user] 重新开始，追问不了。2026-12 加了多轮：
把之前几轮压进 messages，但必须压缩，否则三轮就顶到 128k 上下文。

本文件守住压缩策略本身（不调模型、不连数据库）：
  1. 空会话的历史为空
  2. 一轮 = user + assistant 两条，assistant 保留原文（不剥表格）
  3. 只有最近 3 轮带「display 表格快照」，更早的只留文字
  4. 最多保留 5 轮，再早的整轮丢弃（user/assistant 成对丢）
  5. token 闸门兜底：超长时继续丢最旧一轮
  6. pick_display：优先最后一条 role=display，没有则退回最后一条
  7. stash_snapshot 保留完整行，供暂存与将来导出
  8. clear() 只清对话，不涉及暂存

运行：python tests/test_session.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent_software"))

import session as S  # noqa: E402

fails = []


def check(tag, cond, detail=""):
    print(f"{'PASS' if cond else 'FAIL'}  {tag}  {detail}")
    if not cond:
        fails.append(tag)


def make_round(n, rows=3, answer=None):
    results = [{
        "result_id": n,
        "role": "display",
        "sql": f"SELECT * FROM t WHERE round={n}",
        "columns": ["品类", "销售额_yuan"],
        "rows": [[f"品类{n}", 100.0 * n]] * rows,
        "total": rows,
        "truncated": rows > 25,
    }]
    return S.Round(question=f"问题{n}", answer=answer or f"回答{n}", ok=True,
                   steps=3, tokens=1000, results=results)


# ── 1. 空会话 ──
s = S.AgentSession()
check("空会话历史为空", s.history_messages() == [], f"got={s.history_messages()}")

# ── 2. 一轮：两条消息，assistant 原文保留 ──
s.add_round(S.Round(question="九月卖了啥", answer="答案里有表格：\n| a | b |\n| 1 | 2 |",
                    ok=True, results=make_round(1).results))
h = s.history_messages()
check("一轮两条消息", len(h) == 2, f"len={len(h)}")
check("第一条是 user", h[0]["role"] == "user" and h[0]["content"] == "九月卖了啥")
check("assistant 保留原表格", "| a | b |" in h[1]["content"], h[1]["content"][:40])
check("assistant 带表格快照", "【本轮展示的表】" in h[1]["content"])
check("快照里有 SQL", "round=1" in h[1]["content"])

# ── 3/4. 6 轮：文本只留 5 轮，快照只留最近 3 轮 ──
s = S.AgentSession()
for i in range(1, 7):
    s.add_round(make_round(i))
h = s.history_messages()
check("6 轮只留 5 轮（10 条）", len(h) == 10, f"len={len(h)}")
check("丢掉的是最旧的", h[0]["content"] == "问题2", h[0]["content"])
snap = [i for i, m in enumerate(h) if m["role"] == "assistant" and "【本轮展示的表】" in m["content"]]
check("只有最近 3 轮带快照", len(snap) == 3, f"带快照的条数={len(snap)}")
check("快照属于最后 3 轮", snap == [5, 7, 9], f"indices={snap}")
check("最早的保留轮没有快照", "【本轮展示的表】" not in h[1]["content"])

# ── 5. token 闸门 ──
s = S.AgentSession()
for i in range(1, 4):
    s.add_round(make_round(i, answer="很长" * 20000))
h = s.history_messages()
check("超长时压到一轮", len(h) == 2, f"len={len(h)}")
check("留下的是最新的", h[0]["content"] == "问题3", h[0]["content"])

# ── 6. pick_display ──
rs = [{"result_id": 1, "role": "analysis"}, {"result_id": 2, "role": "display"},
      {"result_id": 3, "role": "analysis"}]
check("优先最后一条 display", S.pick_display(rs)["result_id"] == 2)
check("没有 display 退回最后一条", S.pick_display([{"result_id": 7, "role": "analysis"}])["result_id"] == 7)
check("空结果返回 None", S.pick_display([]) is None)

# ── 7. 暂存快照保留完整行 ──
r = {"sql": "SELECT 1", "columns": ["a"], "rows": [[i] for i in range(40)],
     "total": 40, "truncated": True, "role": "display"}
st = S.AgentSession().stash_snapshot(r)
check("暂存保留全部 40 行（不裁到 25）", len(st["rows"]) == 40, f"len={len(st['rows'])}")
check("暂存带完整 SQL", st["sql"] == "SELECT 1")
check("暂存标题默认空（界面回退显示 SQL）", st["title"] is None)

# ── 8. 快照行数上限 25（给模型的那份） ──
r25 = {"sql": "x", "columns": ["a"], "rows": [[i] for i in range(40)], "total": 40, "truncated": True}
txt = S._snapshot_text(r25)
check("模型快照最多 25 行", txt.count("[") >= 25 and "行数: 40" in txt, txt[-90:].replace("\n", " "))

# ── 9. clear 只清对话 ──
s = S.AgentSession()
s.add_round(make_round(1))
s.clear()
check("clear 后没有轮次", s.rounds == [] and s.history_messages() == [])

print()
if fails:
    print(f"FAILED {len(fails)}: {fails}")
    sys.exit(1)
print("ALL PASS")
