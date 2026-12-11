"""界面展示层的回归测试。

背景：2026-12 起界面改成「左侧结果/暂存卡片（Tab 切换）+ 右侧完整对话流」。
左侧表格由"所有轮次的成功查询"驱动：默认展示本轮 display 那条，下拉里能选回
**之前轮次**的查询（所以新回答不会把旧表顶没），行数提示跟着选中项走；
「暂存」把当前展示那条收进暂存区，暂存独立于会话。

本文件验证这套展示逻辑，不启动 Gradio 服务器、也不调用真实的模型 API。

覆盖：
  1. 多条结果：默认选 display 那条、下拉可见、选项数正确
  2. 单条结果：下拉隐藏，表格照常展示
  3. 无任何成功查询：显示明确空态，不残留上一题表格
  4. 下拉切换：表格与行数提示同时变化（同源）
  5. 超过 500 行：提示同时写"Agent 仅分析前 25 行"和"界面只展示前 500 行"
  6. 切换到不存在的 id：返回空态而不是崩溃
  7. build() 能构造出界面对象
  8. 暂存：收当前表、去重、备注、移出、清空（二次确认）
  9. 重置会话：清对话与结果，但**保留暂存**
 10. 跨轮：新提问后，上一轮的查询仍在下拉里，能选回来（不会丢）

运行：python tests/test_app_display.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))                      # 根目录的 app.py
sys.path.insert(0, str(ROOT / "agent_software"))  # main / tools / session / envelope

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")      # 否则 main.py 里的 OpenAI 客户端会因缺 key 报错

import app  # noqa: E402
import session as S  # noqa: E402
from tools import query_sql as qs  # noqa: E402

fails = []


def check(tag, cond, detail=""):
    print(f"{'PASS' if cond else 'FAIL'}  {tag}  {detail}")
    if not cond:
        fails.append(tag)


def reset():
    """每个场景从干净状态开始，result_id 才能从 1 起算。"""
    app.SESSION.clear()
    app.STASH.clear()
    app._stash_seq = 0
    app._selected_id = None
    app._clear_armed = False
    qs.clear_query_results()


def make_agent(sqls, answer="答案", steps=3):
    """假 agent：执行给定 SQL 后返回固定结构，并像真的一样把本轮记进会话。"""
    def _run(question, session=None):
        start = len(qs.get_query_results())
        for sql in sqls:
            qs.query_sql_func(sql)
        delta = qs.get_query_results()[start:]
        if session is not None:
            session.add_round(S.Round(question=question, answer=answer, ok=True,
                                      steps=steps, tokens=1000, results=delta))
        return {"ok": True, "answer": answer, "steps": steps, "tokens": 1000,
                "tool_trace": [], "error": None, "results": delta}
    return _run


def rows_in(html_text):
    n = html_text.count("<tr>")
    return n - 1 if n else 0          # 减去表头；没有表格时是 0


SMALL = "SELECT * FROM categories"                                    # 3 行
MID = "SELECT * FROM order_status_history"                            # 352 行
TINY = "SELECT order_status, COUNT(*) FROM orders GROUP BY order_status"  # 5 行
HUGE = "SELECT * FROM inventory_daily"                                # 661 行

# ── 1. 一轮里三条成功查询 → 下拉只出"该轮展示的那条"，一轮时隐藏 ──
reset()
app.run_agent = make_agent([SMALL, MID, TINY])
conv, left, trunc, selector, status = app.ask("测试", "干净库")
check("表格用该轮最后一条结果", rows_in(left) == 5, f"表格行数={rows_in(left)} (期望 5)")
check("只有一轮时下拉隐藏", selector.get("visible") is False, str(selector.get("visible")))
check("一轮只出一个选项（回溯器按轮算）",
      len(selector.get("choices") or []) == 1,
      str([c[0][:30] for c in (selector.get("choices") or [])]))
check("默认选中该轮 display 那条", selector.get("value") == 3,
      f"value={selector.get('value')}")
check("行数提示跟着选中的那条", "共 5 行" in trunc, trunc[:80])
check("对话区是 HTML 字符串", isinstance(conv, str) and len(conv) > 0)

# ── 2. 只有一条成功查询 → 下拉隐藏 ──
reset()
app.run_agent = make_agent([SMALL])
_, left2, _, sel2, _ = app.ask("测试", "干净库")
check("单条结果时下拉隐藏", sel2.get("visible") is False, str(sel2.get("visible")))
check("单条结果仍显示表格", rows_in(left2) == 3, f"表格行数={rows_in(left2)}")

# ── 3. 没有任何成功查询 → 明确空态，不残留上一题 ──
reset()
app.run_agent = make_agent([])
_, left3, _, sel3, _ = app.ask("测试", "干净库")
check("无结果时给空态文案", "本次没有可展示的成功查询结果" in left3, left3[:60])
check("无结果时下拉没有可用选项", not (sel3.get("choices") or []),
      str(sel3.get("choices")))
check("无结果时不残留上一题表格", rows_in(left3) == 0)

# ── 4. 下拉切换 → 表格与提示同时变 ──
reset()
app.run_agent = make_agent([SMALL, MID])
app.ask("测试", "干净库")
t1, hint1 = app.switch_result(1)
check("切到查询 1 表格变成 3 行", rows_in(t1) == 3, f"表格行数={rows_in(t1)}")
check("切到查询 1 提示同步", "共 3 行" in hint1, hint1[:80])
t2, hint2 = app.switch_result(2)
check("切到查询 2（352 行）表格全展示", rows_in(t2) == 352, f"表格行数={rows_in(t2)}")
check("切到查询 2 提示写 352 行", "共 352 行" in hint2, hint2[:80])

# ── 5. 超大结果的行数提示 ──
reset()
app.run_agent = make_agent([HUGE])
_, left5, trunc5, _, _ = app.ask("测试", "干净库")
check("661 行：界面只展示 500 行", "界面只展示前 500 行" in trunc5, trunc5[:120])
check("661 行：Agent 仅分析前 25 行", "仅分析前 25 行" in trunc5, trunc5[:120])
check("661 行：表格渲染 500 行", rows_in(left5) == 500, f"表格行数={rows_in(left5)}")

# ── 6. 切换不存在的 id → 空态而非崩溃 ──
t_none, hint_none = app.switch_result(999)
check("切换到不存在的 id 返回空态", "本次没有可展示的成功查询结果" in t_none)
check("不存在 id 时提示为空", hint_none == "")

# ── 7. 默认展示按 role 选：display → 最后一次 ──
rs_mixed = [
    {"result_id": 1, "role": "analysis", "total": 5, "sql": "SELECT 1"},
    {"result_id": 2, "role": "display", "total": 248, "sql": "SELECT 2"},
    {"result_id": 3, "role": "verification", "total": 8, "sql": "SELECT 3"},
]
check("优先选最后一个 display", app._pick_default(rs_mixed)["result_id"] == 2)
rs_no_display = [
    {"result_id": 1, "role": "verification", "total": 3, "sql": "SELECT 1"},
    {"result_id": 2, "role": "analysis", "total": 7, "sql": "SELECT 2"},
]
check("没有 display 时退到最后一条", app._pick_default(rs_no_display)["result_id"] == 2)
check("下拉标签含 role", "display" in app._selector_choices(rs_mixed)[1][0],
      app._selector_choices(rs_mixed)[1][0][:40])

# ── 7b. 每轮只列 display 那条，中间的 analysis 查询不进下拉 ──
reset()
qs.query_sql_func(SMALL, role="analysis")
qs.query_sql_func(TINY, role="display")
qs.query_sql_func(MID, role="analysis")      # 最后一条成功查询，但不是 display
app.SESSION.add_round(S.Round(question="q", answer="a", ok=True,
                              results=qs.get_query_results()))
ch = app._selector_choices_all()
check("每轮只列一条", len(ch) == 1, str([c[0][:26] for c in ch]))
check("列的是 display 那条（不是最后一条）", ch[0][1] == 2, str(ch))

# 整轮都没声明 display → 退回该轮最后一条，并在标签上说明
reset()
qs.query_sql_func(SMALL, role="analysis")
qs.query_sql_func(TINY, role="analysis")
app.SESSION.add_round(S.Round(question="q2", answer="a", ok=True,
                              results=qs.get_query_results()))
ch2 = app._selector_choices_all()
check("没有 display 时退回该轮最后一条", len(ch2) == 1 and ch2[0][1] == 2, str(ch2))
check("标签上标明未声明 display", "未声明 display" in ch2[0][0], ch2[0][0][:40])

# ── 8. 暂存：收下、去重、改名、移除、清空、指令回调 ──
reset()
app.run_agent = make_agent([SMALL, TINY])
app.ask("测试", "干净库")          # 默认选中 TINY（最后一条 display）
html1, msg1 = app.stash_add()
check("暂存后有条目", len(app.STASH) == 1, f"{len(app.STASH)} 条")
check("暂存拿到的是当前展示那条", app.STASH[0]["total"] == 5, str(app.STASH[0].get("total")))
check("暂存条目有 SQL", "GROUP BY" in app.STASH[0]["sql"])
check("暂存条目标题默认空（显示 SQL）", app.STASH[0]["title"] is None)
check("列表渲染出一项", html1.count("data-id='s1'") == 1, str(html1.count("data-id='s1'")))
check("收起态显示 SQL 作为标题", "dsh-st-t1" in html1)
check("未备注时标记 untitled（灰字 SQL 行隐藏）", "dsh-st-untitled" in html1)
check("灰字 SQL 行始终在 DOM 里（改完备注直接露出来）", "dsh-st-t2" in html1)
check("展开区含数据块与 SQL 块", "dsh-st-data" in html1 and "dsh-st-sql" in html1)
check("行数胶囊在框内", "共 5 行" in html1)
check("暂存后有提示", "已暂存" in msg1, msg1[:40])

_, msg_dup = app.stash_add()
check("重复暂存不重复入库", len(app.STASH) == 1, f"{len(app.STASH)} 条")
check("重复暂存给提示", "已经暂存过" in msg_dup, msg_dup[:40])

sid = app.STASH[0]["id"]
app.stash_save_note(sid, "九月品类销售额")
check("备注写进条目", app.STASH[0]["title"] == "九月品类销售额", str(app.STASH[0]["title"]))
check("备注后列表显示代称", "九月品类销售额" in app._render_stash())
check("备注后不再标记 untitled", "dsh-st-untitled" not in app._render_stash())
check("空备注不覆盖原备注", "不能为空" in app.stash_save_note(sid, "   "))
check("原备注还在", app.STASH[0]["title"] == "九月品类销售额")

check("移除给提示", "已移出" in app.stash_remove(sid))
check("移除后暂存为空", app.STASH == [], f"{len(app.STASH)} 条")

app.stash_add()
app.stash_add()
_, m5 = app.stash_clear()
check("第一次点清空只是提示", "再点一次" in m5, m5[:60])
h6, m6 = app.stash_clear()
check("第二次点才真清", app.STASH == [], f"{len(app.STASH)} 条")
check("清空后列表回到空态", "暂存是空的" in h6, h6[:40])

# 页面 JS 回传的指令（模拟点击「确定」/「移除」）
import json as _json  # noqa: E402
app.stash_add()
sid = app.STASH[0]["id"]
_, m7 = app.stash_apply(_json.dumps({"act": "rename", "id": sid, "title": "改名测试"}))
check("指令改名生效", app.STASH[0]["title"] == "改名测试", str(app.STASH[0]["title"]))
_, m8 = app.stash_apply(_json.dumps({"act": "remove", "id": sid}))
check("指令移除生效", app.STASH == [], f"{len(app.STASH)} 条")
check("非法指令不炸", app.stash_apply("not-json")[1] == "")

# 展开区：最多 5 行 + 一行省略号（没显示完才加）
r_many = {"columns": ["a", "b"], "rows": [[i, i] for i in range(9)], "total": 9}
check("没显示完 → 带省略号行", "dsh-anymore" in app._stash_table(r_many))
check("省略号行每列一个点", app._stash_table(r_many).count("<td>…</td>") == 2)
check("只渲染 5 行数据（含表头与省略号行共 7 个 <tr>）",
      app._stash_table(r_many).count("<tr") == 7,
      str(app._stash_table(r_many).count("<tr")))
r_all = {"columns": ["a"], "rows": [[1], [2]], "total": 2}
check("全部显示完 → 不加省略号行", "dsh-anymore" not in app._stash_table(r_all))
# ── 9. 重置会话保留暂存 ──
reset()
app.run_agent = make_agent([SMALL])
app.ask("测试", "干净库")
app.stash_add()
n_stash = len(app.STASH)
out = app.reset_session()
check("reset 返回 6 个值", len(out) == 6, f"{len(out)}")
check("重置清掉输入框", out[0] == "")
check("重置清掉表格", rows_in(out[2]) == 0)
check("重置后暂存还在", len(app.STASH) == n_stash, f"{len(app.STASH)} 条")
check("重置清空后端结果", qs.get_query_results() == [], f"{len(qs.get_query_results())} 条")
check("重置提示说明暂存保留", "暂存保留" in out[5], out[5][:40])

# ── 10. 跨轮：新提问不会把上一轮的表顶没 ──
reset()
app.run_agent = make_agent([SMALL])
app.ask("第一轮问题", "干净库")          # 第 1 轮：1 条结果，result_id=1
app.run_agent = make_agent([TINY])
_, left_t, _, sel_t, _ = app.ask("第二轮问题", "干净库")   # 第 2 轮：result_id=2
labels = [c[0] for c in (sel_t.get("choices") or [])]
check("第二轮后下拉有 2 条（本轮 + 上一轮）", len(labels) == 2, str(labels))
check("下拉里能认出轮次", any("第 2 轮" in x for x in labels) and
      any("第 1 轮" in x for x in labels), str(labels))
check("默认仍展示本轮结果", sel_t.get("value") == 2, str(sel_t.get("value")))
back, hint_back = app.switch_result(1)
check("能切回上一轮的表", rows_in(back) == 3, f"表格行数={rows_in(back)}")
check("切回后提示对得上", "共 3 行" in hint_back, hint_back[:80])

app._selected_id = 1
h_old, m_old = app.stash_add()
check("上一轮的表也能暂存", len(app.STASH) == 1 and app.STASH[0]["total"] == 3,
      f"{len(app.STASH)} 条")

# ── 11. 空输入点「提问」：不能停在"正在查询中" ──
reset()
app.run_agent = make_agent([SMALL])
app.ask("测试", "干净库")
load = app.loading_state("   ")
flat = "".join(str(x) for x in load)
check("空输入不进加载态", "正在查询中" not in flat, flat[:80])
check("空输入给出提示", "请先输入问题" in str(load[2]), str(load[2])[:60])

out_empty = app.ask("", "干净库")
flat2 = "".join(str(x) for x in out_empty)
check("空输入直接调用也不留加载文案", "正在查询中" not in flat2, flat2[:80])
check("空输入不冲掉上一轮对话", "dsh-msg" in out_empty[0])
check("空输入不冲掉上一轮表格", rows_in(out_empty[1]) == 3, f"表格行数={rows_in(out_empty[1])}")
check("非空输入才显示加载态", "正在查询中" in app.loading_state("九月卖了多少")[0])

# ── 12. build() 能构造出界面（不 launch） ──
reset()
demo = app.build()
check("build() 成功构造界面", demo is not None, type(demo).__name__)

print()
print("失败项:", fails if fails else "无")
sys.exit(1 if fails else 0)
