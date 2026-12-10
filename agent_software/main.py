import os, json
import envelope
import session as session_store
from openai import OpenAI
from dotenv import load_dotenv
from tools import all_tools_schema, available_functions
from tools import query_sql

load_dotenv()

MODEL_NAME = os.getenv("MODEL_NAME")
MAX_STEPS = 12
TEMPERATURE = 0.2   # 评测冻结值：SQL 生成与工具调用需要稳定；改它等于改评测条件

client = OpenAI(
    api_key=os.getenv("API_KEY"),
    base_url=os.getenv("BASE_URL"),
)

SYSTEM_PROMPT = (
    "你是数据分析助手。需要查数据时调用 query_sql 工具，基于真实结果回答。\n"
    "注意：项目数据库是 SQLite，不要用错语言。\n"
    "\n"
    "【必须遵守的规则】\n"
    "1. 涉及订单的统计，默认只计算 order_status 为「已完成」的订单，并在回答里说明这个默认。\n"
    "2. 金额字段在库中以「分」存储，但 query_sql 已在返回前自动换算成「元」，返回的数值直接就是元。不要在 SQL 或回答里再做换算（除以 100、乘以 0.01）。"
    "若用户要求降低金额精度（取整、抹零、不要小数），直接拒绝，并说明这类敏感数据不支持降低精度。\n"
    "3. 查询结果为空时如实说明，不得编造，也不得硬给候选答案。\n"
    "4. 涉及历史事实时，用事件发生时的数据判断，不要用当前状态去过滤历史成交。\n"
    "5. 排名出现并列时全部列出，不要只挑一个。\n"
    "6. 回答要说明关键范围、默认口径和数据限制。\n"
    "7. 涉及统计口径、指标算法、时间范围、金额单位、状态取值等业务定义时，必须先调用 policy_lookup 查询项目规定，"
    "不得自行假设。若必须使用规则覆盖范围之外的方法，须向用户说明所用口径及理由。\n"
    "8. 需要确认表名、字段名、枚举取值或字段含义时，先调 inspect_schema 查看结构，不要用 SELECT name, sql FROM sqlite_master 或猜字段名。\n"
    "9. 结果被截断时（truncated 为 true）：只需说明总行数与你实际看到的行数（例如「共 31 行，你看到的是前 25 行」），不得声称已列出全部数据；不要自行补查缺失部分。完整数据由界面展示，界面最多 500 行。\n"
    "10. 不要在回答里重复绘制结果表格——表格由界面渲染。你的回答只写结论、口径说明和数据限制。\n"
    "11. 写 SQL 时给每个结果列起简洁的中文别名（如 `AS \"商品\"`、`AS \"销量\"`），用双引号包裹，让表格无需额外解释即可阅读；不要用 cnt、col1、SUM(...) 这类原始列名。\n"
    "12. 只有 query_sql 成功返回结果时，才可以声称界面会展示对应表格。查询报错或没有成功结果时，必须如实说明查询失败，不得假设界面展示了未成功获取的数据。\n"
    "13. 调用 query_sql 时用 role 标注用途：role=\"display\" 表示这条结果就是给用户看的最终表（一题通常只有一条，就是回答里引用的那张）；role=\"verification\" 表示校验或核对（如计数、查重、状态自检），不是给用户看的结论；其余中间分析用 role=\"analysis\"（默认）。\n"
    "14. 口径要求的对象即使没有数据也必须点名：例如「所有商品」中某商品本月零销量、「所有客户」中某客户无订单，要在回答里写出这些对象的名字和 0，不能只说「另有 N 个」——点名不属于重复表格。"
)

# 多轮时追加在 system 末尾（单轮不走这段，评测条件不变）
HISTORY_NOTE = (
    "\n"
    "\n"
    "【本会话之前的轮次】上面是同一会话里更早几轮的问与答。注意：\n"
    "- 里面的表格是**当时的快照**，只用来理解用户在说什么（「刚才那张」「这个」指的就是它）。\n"
    "- 需要新数字时重新调用 query_sql，不要凭快照里的数作答。\n"
    "- 用户没重新指明范围时，沿用他提问里出现过的口径。"
)


def _record_round(session, question, out, start_idx):
    """把本轮记进会话。session 为 None 时原样返回（单轮行为不变）。"""
    if session is None:
        return out
    results = query_sql.get_query_results()[start_idx:]
    rnd = session.add_round(session_store.Round(
        question=question,
        answer=out.get("answer"),
        ok=bool(out.get("ok")),
        error=out.get("error"),
        steps=out.get("steps") or 0,
        tokens=out.get("tokens") or 0,
        tool_trace=out.get("tool_trace") or [],
        results=results,
    ))
    out["results"] = results
    out["display_id"] = (rnd.display or {}).get("result_id")
    return out


def run_agent(question: str, session=None) -> dict:
    """跑一次完整对话，返回回答与完整工具轨迹。

    不传 session = 单轮（22 题评测与旧脚本走这条，行为不变）；
    传 AgentSession = 多轮：把之前几轮压进 messages，并把本轮记进会话。

    返回：
        {
          "ok": bool,              # 是否正常收尾（撞步数上限则 False）
          "answer": str | None,
          "steps": int,
          "tokens": int,
          "tool_trace": [...],
          "error": str | None,
          "results": [...],        # 仅多轮模式：本轮成功的查询结果
        }
    """
    history = session.history_messages() if session is not None else []
    messages = [{"role": "system",
                 "content": SYSTEM_PROMPT + (HISTORY_NOTE if history else "")}]
    messages.extend(history)
    messages.append({"role": "user", "content": question})

    # 本轮结果的起点：之前轮次的结果留在缓存里，界面按轮取用
    start_idx = len(query_sql.get_query_results()) if session is not None else 0
    tool_trace = []
    tokens = 0
    steps = 0

    for step in range(MAX_STEPS):
        steps = step + 1
        resp = client.chat.completions.create(
            model=MODEL_NAME,
            messages=messages,
            tools=all_tools_schema,
            temperature=TEMPERATURE,
        )
        if resp.usage:
            tokens += resp.usage.total_tokens
        msg = resp.choices[0].message

        if not msg.tool_calls:
            return _record_round(session, question, {
                "ok": True,
                "answer": msg.content,
                "steps": steps,
                "tokens": tokens,
                "tool_trace": tool_trace,
                "error": None,
            }, start_idx)

        messages.append(msg)

        for call in msg.tool_calls:
            name = call.function.name
            entry = {
                "seq": len(tool_trace) + 1,
                "step": steps,
                "tool": name,
                "args": None,
                "ok": False,
                "error_type": None,
                "error_message": None,
            }

            fn = available_functions.get(name)
            if fn is None:
                entry["error_type"] = "bad_parameter"
                entry["error_message"] = f"没有名为{name}的工具"
                result = envelope.fail("bad_parameter", entry["error_message"])
            else:
                try:
                    args = json.loads(call.function.arguments)
                except json.JSONDecodeError:
                    entry["error_type"] = "bad_parameter"
                    entry["error_message"] = "参数不是合法的JSON"
                    result = envelope.fail("bad_parameter", entry["error_message"])
                else:
                    entry["args"] = args
                    try:
                        result = fn(**args)
                        parsed = json.loads(result)
                        entry["ok"] = bool(parsed.get("ok"))
                        entry["error_type"] = parsed.get("error_type")
                        entry["error_message"] = parsed.get("error_message")
                    except TypeError as e:
                        # 参数对不上（多传/漏传/类型错）：模型改参数重试有意义
                        entry["error_type"] = "bad_parameter"
                        entry["error_message"] = f"工具 {name} 参数不匹配：{e}"
                        result = envelope.fail("bad_parameter", entry["error_message"],
                                               retryable=True)
                    except Exception as e:
                        # 工具自身异常：不诱导重试，把类型和原因暴露出来
                        entry["error_type"] = "internal"
                        entry["error_message"] = f"工具 {name} 执行异常：{type(e).__name__}: {e}"
                        result = envelope.fail("internal", entry["error_message"])

            tool_trace.append(entry)
            messages.append({
                "role": "tool",
                "tool_call_id": call.id,
                "content": result,
            })

    return _record_round(session, question, {
        "ok": False,
        "answer": None,
        "steps": steps,
        "tokens": tokens,
        "tool_trace": tool_trace,
        "error": f"达到最大步数 {MAX_STEPS}，已停止",
    }, start_idx)


if __name__ == "__main__":
    out = run_agent("退货率最高的商品是哪个？")
    print(f"ok={out['ok']}  steps={out['steps']}  tokens={out['tokens']}")
    for t in out["tool_trace"]:
        print(f"  [{t['step']}] {t['tool']}  ok={t['ok']}  {t['error_type'] or ''}")
    print("-" * 60)
    print(out["answer"] or out["error"])
