"""多轮接线的冒烟测试：不花 API，用假 client 走两轮。

验的是 main.run_agent 的接线本身：
  1. 第一轮问完，第二轮发出去的 messages 里带着第一轮的问题与回答
  2. 多轮时 system 末尾带上【本会话之前的轮次】提示；单轮时不带（评测条件不变）
  3. 返回结果里带 results / display_id，会话里多了一个 round
  4. 单轮模式（不传 session）行为不变：仍然只有 system + user 两条

运行：python tests/test_multiturn_wiring.py
"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

# 先占位，避免依赖 .env（load_dotenv 不会覆盖已有环境变量）
os.environ.setdefault("API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "http://127.0.0.1:9/v1")
os.environ.setdefault("MODEL_NAME", "test-model")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent_software"))

import main  # noqa: E402
from tools import query_sql as qs  # noqa: E402

fails = []


def check(tag, cond, detail=""):
    print(f"{'PASS' if cond else 'FAIL'}  {tag}  {detail}")
    if not cond:
        fails.append(tag)


class FakeCall:
    def __init__(self, cid, name, arguments):
        self.id = cid
        self.function = SimpleNamespace(name=name, arguments=arguments)


class FakeMsg:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls


class FakeCompletions:
    """按脚本依次返回预设响应，同时记下每次实际发出去的 messages。"""

    def __init__(self, script):
        self.script = list(script)
        self.sent = []

    def create(self, **kwargs):
        msgs = kwargs["messages"]
        self.sent.append([m if isinstance(m, dict) else {"role": getattr(m, "role", "?"),
                                                        "content": getattr(m, "content", "")}
                          for m in msgs])
        return SimpleNamespace(
            choices=[SimpleNamespace(message=self.script.pop(0))],
            usage=SimpleNamespace(total_tokens=100),
        )


def install(script):
    fc = FakeCompletions(script)
    main.client = SimpleNamespace(chat=SimpleNamespace(completions=fc))
    return fc


def roles(msgs):
    return [m["role"] for m in msgs]


# ── 单轮：行为不变 ──
qs.clear_query_results()
fc = install([FakeMsg(content="单轮回答")])
out = main.run_agent("单轮问题")
check("单轮只有 system+user", roles(fc.sent[0]) == ["system", "user"], str(roles(fc.sent[0])))
check("单轮 system 不带多轮提示", "本会话之前的轮次" not in fc.sent[0][0]["content"])
check("单轮返回没有 results 字段", "results" not in out)
check("单轮回答正确", out["answer"] == "单轮回答")

# ── 多轮：第一轮调工具，第二轮直接回答 ──
qs.clear_query_results()
sess = main.session_store.AgentSession()
fc = install([
    FakeMsg(tool_calls=[FakeCall("c1", "query_sql",
                                 '{"sql": "SELECT COUNT(*) AS n FROM orders", "role": "display"}')]),
    FakeMsg(content="一共 110 单。"),
    FakeMsg(content="刚才那 110 单里没有退货。"),
])

out1 = main.run_agent("一共多少单？", session=sess)
check("第一轮 ok", out1["ok"] is True)
check("第一轮带 results", len(out1.get("results") or []) == 1, f"{len(out1.get('results') or [])} 条")
check("第一轮 display_id 指向那条", out1.get("display_id") == out1["results"][0]["result_id"])
check("会话里有 1 轮", len(sess.rounds) == 1)
check("第一轮 system 无历史提示（此前没有历史）", "本会话之前的轮次" not in fc.sent[0][0]["content"])

out2 = main.run_agent("那有退货吗？", session=sess)
r2 = roles(fc.sent[-1])
check("第二轮 messages = system+历史两轮+新问题",
      r2 == ["system", "user", "assistant", "user"], str(r2))
check("第二轮 system 带历史提示", "本会话之前的轮次" in fc.sent[-1][0]["content"])
check("历史里有第一轮的问题", fc.sent[-1][1]["content"] == "一共多少单？")
hist = fc.sent[-1][2]["content"]
check("历史里有第一轮的回答", "一共 110 单。" in hist)
check("历史里有第一轮的表格快照", "【本轮展示的表】" in hist and "SELECT COUNT(*)" in hist)
check("第二轮回答正确", out2["answer"] == "刚才那 110 单里没有退货。")
check("会话里有 2 轮", len(sess.rounds) == 2)
check("current_results 取最后一轮", sess.current_results() == [] or
      len(sess.current_results()) == len(sess.rounds[-1].results))

# ── 重置只清对话 ──
sess.clear()
check("clear 后重发不再带历史", (install([FakeMsg(content="ok")]),
                                  main.run_agent("新问题", session=sess))[0].sent[0][0]["content"].find("本会话之前的轮次") == -1)

print()
if fails:
    print(f"FAILED {len(fails)}: {fails}")
    sys.exit(1)
print("ALL PASS")
