"""多轮会话状态：把「之前几轮」压成可以重发的 messages。

为什么需要压缩
--------------
单题已经要 ~35k tokens（模型每一步都带着全部 tool 返回）。多轮如果把历史原样
重发，三轮就逼近 128k 上限，而且中间过程（analysis / verification）本来就只是
脚手架——本轮算完就没用了，留着反而会让模型懒得重查。

策略（2026-12-10 与用户确认）
----------------------------
- 每轮保留：用户问题原文 + 助手回答原文（**不剥表格**，最多只留 5 轮，量可控）
- 其中**最近 3 轮**额外附「该轮 display 的表格快照」：SQL + 列名 + 行数/截断标记
  + 全部返回行（≤25 行，即 Agent 本轮实际看到的那份）
- `analysis` / `verification` 的结果**不进历史**（模型需要数字会自己重查）
- 文本最多 5 轮，再早的整轮丢弃；另有 token 估算闸门兜底

这个模块不导入 openai、不碰网络，可以单独跑测试。
"""

import json

# 保留多少轮的问答文本
MAX_TEXT_ROUNDS = 5
# 其中最近多少轮额外带表格快照
MAX_SNAPSHOT_ROUNDS = 3
# 快照最多带多少行（与 query_sql 给 Agent 的 _AGENT_LIMIT 一致）
MAX_SNAPSHOT_ROWS = 25
# 历史总长度闸门（按字符估算 token：中文约 2 字符/token，这里取保守值）
MAX_HISTORY_TOKENS = 24000


def estimate_tokens(text: str) -> int:
    """粗估 token 数。只用于"要不要丢最旧一轮"的判断，不追求精确。"""
    return max(1, len(text) // 2)


def pick_display(results: list):
    """挑出这一轮"用户在看的那张表"。

    有 role=display 的取最后一条；没有就退回最后一条成功结果；一条都没有返回 None。
    （与 app.py 的 _pick_default 同规则，避免界面和上下文对不上）
    """
    if not results:
        return None
    for item in reversed(results):
        if item.get("role") == "display":
            return item
    return results[-1]


def _snapshot_text(result: dict) -> str:
    """把一条结果压成给模型看的紧凑快照。"""
    rows = [list(r) for r in (result.get("rows") or [])][:MAX_SNAPSHOT_ROWS]
    total = result.get("total")
    truncated = result.get("truncated")
    head = "【本轮展示的表】"
    lines = [
        head,
        f"SQL: {result.get('sql') or ''}",
        "列: " + "、".join(result.get("columns") or []),
        f"行数: {total}" + ("（结果被截断，下面是前 %d 行）" % len(rows) if truncated else "（未截断）"),
        "数据: " + json.dumps(rows, ensure_ascii=False),
    ]
    return "\n".join(lines)


class Round:
    """一轮问答的完整记录（界面渲染消息流、后端拼历史都用它）。"""

    __slots__ = ("question", "answer", "ok", "error", "steps", "tokens",
                 "tool_trace", "results", "display")

    def __init__(self, question, answer=None, ok=False, error=None, steps=0,
                 tokens=0, tool_trace=None, results=None):
        self.question = question
        self.answer = answer
        self.ok = ok
        self.error = error
        self.steps = steps
        self.tokens = tokens
        self.tool_trace = list(tool_trace or [])
        self.results = list(results or [])
        self.display = pick_display(self.results)

    def as_dict(self) -> dict:
        return {
            "question": self.question,
            "answer": self.answer,
            "ok": self.ok,
            "error": self.error,
            "steps": self.steps,
            "tokens": self.tokens,
            "tool_trace": self.tool_trace,
            "results": self.results,
            "display_id": (self.display or {}).get("result_id"),
        }


class AgentSession:
    """单用户、单会话的内存状态。进程重启即丢，与"不做持久化"的约定一致。"""

    def __init__(self):
        self.rounds = []

    def add_round(self, rnd: Round):
        self.rounds.append(rnd)
        return rnd

    def clear(self):
        """重置会话：清对话与结果。**不碰暂存**（暂存由界面单独管）。"""
        self.rounds.clear()

    def history_messages(self) -> list:
        """把最近几轮压成 user/assistant 交替的 messages（不含本轮问题）。

        刻意不复用原始 tool 消息：跨轮重放 tool_calls 要维护 tool_call_id 配对，
        而且会把几十条中间结果原样带回来——正是要避免的东西。
        """
        rounds = self.rounds
        if not rounds:
            return []

        # 只取最近 MAX_TEXT_ROUNDS 轮
        recent = rounds[-MAX_TEXT_ROUNDS:]
        msgs = []
        for i, rnd in enumerate(recent):
            distance = len(recent) - 1 - i          # 0 = 最近一轮
            msgs.append({"role": "user", "content": rnd.question})

            content = rnd.answer or rnd.error or "（这一轮没有正常收尾）"
            if distance < MAX_SNAPSHOT_ROUNDS and rnd.display:
                content = content + "\n\n" + _snapshot_text(rnd.display)
            msgs.append({"role": "assistant", "content": content})

        # token 闸门：从最旧的一轮整轮丢（保持 user/assistant 成对）
        while len(msgs) > 2:
            total = sum(estimate_tokens(m["content"]) for m in msgs)
            if total <= MAX_HISTORY_TOKENS:
                break
            msgs = msgs[2:]
        return msgs

    # ── 界面需要的只读视图 ──
    def current_results(self):
        """当前轮（最后一轮）的成功查询结果，供结果下拉使用。"""
        return list(self.rounds[-1].results) if self.rounds else []

    def stash_snapshot(self, result: dict) -> dict:
        """把一条 query 结果转成暂存条目（完整 SQL + 列 + 完整行，供将来导出）。"""
        return {
            "sql": result.get("sql") or "",
            "columns": list(result.get("columns") or []),
            "rows": [list(r) for r in (result.get("rows") or [])],
            "total": result.get("total"),
            "truncated": bool(result.get("truncated")),
            "role": result.get("role"),
            "title": None,
        }
