"""Data Analysis Agent 的 Gradio 演示页面。

布局：
    顶栏      左：标题 + 项目解释        右：数据库胶囊（干净库 / 脏库）
    左上      提问框（固定高）+ 提问 / 清空
    左下      结果表格区（固定高、带边框、超出可滚动）
    右下      卡片区，Tab 切换「回复」与「工具轨迹」（固定高、带边框、超出可滚动）

约定：
- 结果区只放表格；「回复」里把表格去掉，只留文字说明，避免两处重复。
- 一次提问可能产生多条成功查询：默认展示最近一条，多条时可下拉切换；程序不再猜"哪条是主结果"。
- 数据库切换用原生 Radio + CSS 胶囊，选中状态由浏览器维护，不依赖动态 class。

本文件只调用后端，不改动 main.py / tools/ 的任何逻辑。
"""
import html
import json
import os
import re
import sys
import time
from pathlib import Path

# 本文件在仓库根目录（平台要求入口放根目录），后端模块在 agent_software/ 下。
# 把那个目录加进导入根，才能 from main import ... / from tools import ...
sys.path.insert(0, str(Path(__file__).resolve().parent / "agent_software"))

import gradio as gr

from main import run_agent
from session import AgentSession, pick_display
from tools.query_sql import (
    set_db, get_query_results, get_result_by_id, clear_query_results,
)

EXAMPLES = [
    "九月都卖出去啥了？各卖了多少？",
    "按品类算，各卖了多少钱？",
    "现在哪个商品快卖断货了？",
    "一共退过几次货？都退了什么？",
    "哪三个客户花钱最多？",
    "九月完成了多少笔订单？",
]

_EMPTY = "<div class='dsh-empty'>还没有结果</div>"
_EMPTY_REPLY = "_提问后，这里会显示分析结论。_"
_EMPTY_TRACE = "<div class='dsh-empty'>还没有工具调用</div>"
_LOADING = (
    "<div class='dsh-loading'>"
    "<span class='dsh-spinner'></span>正在查询中……</div>"
)
_LOADING_MD = "正在查询中……"


# 结果卡片现在用 Tab 承载，标题由 Tab 标签显示，所以内容里不再重复标题
_RESULT_EMPTY = _EMPTY
_RESULT_LOADING = _LOADING
# 本次提问没有任何一条成功查询时显示的空态：不显示上一题残影，也不从回答里猜表
_NO_RESULT = "<div class='dsh-empty'>本次没有可展示的成功查询结果</div>"

CSS = """
/* ───────── 设计变量 ───────── */
:root {
  --dsh-bg: #f5f6f8;
  --dsh-card: #ffffff;
  --dsh-soft: #f7f8fa;
  --dsh-border: #e4e8ee;
  --dsh-border-strong: #d5dbe4;
  --dsh-text: #1b1f27;
  --dsh-muted: #6a7280;
  --dsh-accent: #4f46e5;
  --dsh-accent-hover: #4338ca;
  --dsh-accent-soft: #eef0ff;
  --dsh-btn-primary-text: #ffffff;
  --dsh-pill-shadow: 0 1px 2px rgba(17,24,39,.12);
  --dsh-code-bg: #f6f7f9;
  --dsh-ok-bg: #e7f6ed;  --dsh-ok-fg: #177245;
  --dsh-fail-bg: #fdecec; --dsh-fail-fg: #c0392b;
  --dsh-shadow: 0 1px 2px rgba(17,24,39,.04), 0 6px 18px rgba(17,24,39,.04);
  --dsh-radius: 14px;
  --dsh-result-h: 420px;
}
/* Gradio 的暗色由 body.dark 驱动，不跟媒体查询，这里显式覆盖一次 */
body.dark {
  --dsh-bg: #0d1117; --dsh-card: #161b22; --dsh-soft: #1b2129;
  --dsh-border: #2d333b; --dsh-border-strong: #3d444d;
  --dsh-text: #e6edf3; --dsh-muted: #9198a3;
  --dsh-accent: #8b93ff; --dsh-accent-hover: #a5abff;
  --dsh-accent-soft: rgba(99,102,241,.16);
  --dsh-btn-primary-text: #0b0f14;
  --dsh-pill-shadow: 0 1px 2px rgba(0,0,0,.55);
  --dsh-code-bg: #0f141b;
  --dsh-ok-bg: #12301f; --dsh-ok-fg: #56d364;
  --dsh-fail-bg: #3a1d20; --dsh-fail-fg: #ff7b72;
  --dsh-shadow: none;
}

/* ───────── 页面骨架 ───────── */
.gradio-container {
  width: 100% !important;
  max-width: 1240px !important;
  margin: 0 auto !important;
  background: transparent !important;
}
body, .gradio-container {
  font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI",
               "PingFang SC", "Microsoft YaHei", sans-serif !important;
  color: var(--dsh-text);
}
gradio-app, .gradio-container, .main.fillable { background: var(--dsh-bg) !important; }
.main.fillable { padding: 28px 32px 28px !important; }
footer { display: none !important; }

/* ───────── 顶栏 ───────── */
.dsh-header-wrap, .dsh-header-wrap .html-container { padding: 0 !important; }
.dsh-header { padding: 2px 0 6px; }
.dsh-title {
  font-size: 30px; font-weight: 700; letter-spacing: -.02em;
  line-height: 1.2; color: var(--dsh-text); margin: 0;
}
.dsh-sub {
  margin-top: 8px; font-size: 14px; line-height: 1.65;
  color: var(--dsh-muted); max-width: 640px;
}

/* 数据库胶囊：外框浅灰、选中白底浮起 */
.pill-radio {
  display: flex !important; align-items: flex-start !important;
  justify-content: flex-end; flex-grow: 0 !important; align-self: stretch;
  width: 100% !important; min-width: 0 !important; height: auto !important;
  padding: 0 !important; margin: 6px 0 0 !important;
  border: none !important; background: transparent !important;
  box-shadow: none !important; overflow: visible !important;
}
.pill-radio .wrap:has(label) {
  display: inline-flex !important; flex-wrap: nowrap !important;
  align-items: center !important; height: auto !important;
  gap: 2px !important; padding: 3px !important;
  border: 1px solid var(--dsh-border-strong) !important;
  border-radius: 999px !important;
  background: var(--dsh-soft) !important;
}
.pill-radio label {
  margin: 0 !important; padding: 3px 16px !important;
  border: none !important; border-radius: 999px !important;
  background: transparent !important; color: var(--dsh-muted) !important;
  font-size: 12.5px !important; font-weight: 600 !important;
  line-height: 1.6 !important; box-shadow: none !important;
  cursor: pointer !important; transform: none !important;
}
.pill-radio label:hover { color: var(--dsh-text) !important; background: transparent !important; }
.pill-radio label.selected,
.pill-radio label:has(input:checked) {
  background: var(--dsh-card) !important; color: var(--dsh-text) !important;
  box-shadow: var(--dsh-pill-shadow) !important;
}
.pill-radio label + label { border-left: none !important; }
.pill-radio input { display: none !important; }

/* ───────── 两栏 ───────── */
.dsh-left, .dsh-right { gap: 14px !important; }
/* contain:size 让右栏不参与撑高整行：高度只由左栏决定，右栏再随行拉伸 */
.dsh-right { position: relative; align-self: stretch; contain: size; overflow: visible !important; }
.dsh-right > .tabs { flex: 1 1 auto; min-height: 0; }
/* 统计条目挂在卡片下边框外侧：不占卡片高度，两张卡片的下边框仍然对齐 */
.dsh-meta-wrap {
  position: absolute !important; top: 100% !important; right: 0 !important;
  margin-top: 10px !important; z-index: 4;
  width: auto !important; max-width: none !important;
  padding: 0 !important; pointer-events: none !important;
}
.dsh-meta-wrap:not(:has(.dsh-meta)) { display: none !important; }

/* ───────── 输入卡片 ───────── */
.form:has(.dsh-input) {
  background: transparent !important;
  border: none !important; box-shadow: none !important;
  padding: 0 !important;
}
.dsh-input {
  padding: 0 !important; border: none !important;
  background: transparent !important; box-shadow: none !important;
}
.dsh-input label.container {
  display: block !important; padding: 12px 14px 10px !important;
  border: 1px solid var(--dsh-border) !important;
  border-radius: var(--dsh-radius) !important;
  background: var(--dsh-card) !important;
  box-shadow: var(--dsh-shadow) !important;
  transition: border-color .15s ease, box-shadow .15s ease;
}
.dsh-input label.container:focus-within {
  border-color: var(--dsh-accent) !important;
  box-shadow: 0 0 0 3px var(--dsh-accent-soft) !important;
}
.dsh-input span[data-testid="block-info"] {
  display: block !important; margin: 0 0 8px !important; padding: 0 !important;
  background: transparent !important; border: none !important;
  border-radius: 0 !important; color: var(--dsh-muted) !important;
  font-size: 12px !important; font-weight: 600 !important;
  letter-spacing: .04em; line-height: 1.4;
}
.dsh-input textarea {
  background: transparent !important; border: none !important;
  box-shadow: none !important; padding: 0 !important;
  color: var(--dsh-text) !important;
  font-size: 14.5px !important; line-height: 1.65 !important;
  resize: none !important;
}
.dsh-input textarea::placeholder { color: #9aa3af !important; }
.dsh-input textarea:focus { outline: none !important; }

/* 按钮：叠放在输入卡右上角，与「提问」同一条基线 */
.dsh-left { position: relative; }
.dsh-actions {
  position: absolute !important; top: 8px; right: 14px; z-index: 50;
  width: fit-content !important; pointer-events: none !important;
  gap: 8px !important; justify-content: flex-end !important;
}
.dsh-actions button { pointer-events: auto !important; }
.dsh-actions button {
  flex: 0 0 auto !important; width: auto !important;
  min-width: 0 !important; max-width: none !important;
  height: 26px !important; min-height: 26px !important;
  padding: 0 14px !important; border-radius: 8px !important;
  font-size: 12px !important; font-weight: 600 !important; line-height: 1 !important;
  box-shadow: none !important; transition: background .15s ease, border-color .15s ease;
}
.dsh-actions button.primary {
  background: var(--dsh-accent) !important; color: var(--dsh-btn-primary-text) !important;
  border: 1px solid var(--dsh-accent) !important; padding: 0 16px !important;
}
.dsh-actions button.primary:hover { background: var(--dsh-accent-hover) !important; }
.dsh-actions button.secondary {
  background: var(--dsh-card) !important; color: var(--dsh-text) !important;
  border: 1px solid var(--dsh-border-strong) !important;
}
.dsh-actions button.secondary:hover { background: var(--dsh-soft) !important; }

/* ───────── 查询选择器 ───────── */
/* 标题与行数提示排在同一行，标题由 _trunc_html 渲染，Dropdown 自带 label 关掉 */
.dsh-trunc-wrap {
  margin: -2px 0 -8px !important;
  padding: 0 !important; width: auto !important; min-width: 0 !important;
}
.dsh-trunc-wrap .html-container,
.dsh-trunc-wrap .prose {
  padding: 0 !important; margin: 0 !important; min-height: 0 !important;
}
.dsh-trunc-wrap:not(:has(.dsh-meta)) { display: none !important; }
.dsh-meta.dsh-meta-left { justify-content: flex-start; }
.dsh-meta span.dsh-sel-chip {
  padding: 2px 8px; border-radius: 6px;
  background: var(--dsh-accent-soft); border: 1px solid transparent;
  color: var(--dsh-accent); font-weight: 600;
}

/* ───────── 结果卡片 ───────── */
.dsh-card-head {
  flex: 0 0 auto;
  margin: 0 0 10px; color: var(--dsh-muted);
  font-size: 12px; font-weight: 600; letter-spacing: .04em; line-height: 1.4;
}
.dsh-left .block.scroll-area {
  height: var(--dsh-result-h) !important;
  padding: 0 !important;
  border: 1px solid var(--dsh-border) !important;
  border-radius: var(--dsh-radius) !important;
  background: var(--dsh-card) !important;
  box-shadow: var(--dsh-shadow) !important;
  overflow: auto !important;
  box-sizing: border-box !important;
  display: flex !important; flex-direction: column !important;
}
.dsh-left .block.scroll-area > .html-container {
  display: flex !important; flex-direction: column !important;
  flex: 1 1 auto !important; min-height: 0 !important;
  box-sizing: border-box !important;
  padding: 14px 18px !important;
}
.dsh-left .block.scroll-area > .html-container > .prose {
  display: flex !important; flex-direction: column !important;
  flex: 1 1 auto !important; min-height: 0 !important;
}

/* elem_classes 会同时落到内层 .prose 上，这里把内层样式清掉，避免双层边框 */
.prose.scroll-area {
  height: auto !important; padding: 0 !important; margin: 0 !important;
  border: none !important; border-radius: 0 !important;
  background: transparent !important; overflow: visible !important;
}

/* 滚动条 */
.block.scroll-area::-webkit-scrollbar { width: 10px; height: 10px; }
.block.scroll-area::-webkit-scrollbar-thumb {
  background: var(--dsh-border-strong); border-radius: 999px;
  border: 2px solid var(--dsh-card);
}
.block.scroll-area::-webkit-scrollbar-track { background: transparent; }
.block.scroll-area { scrollbar-width: thin; scrollbar-color: var(--dsh-border-strong) transparent; }

/* ───────── 右侧卡片 ───────── */
.dsh-right .tabs {
  display: flex !important; flex-direction: column !important;
  min-height: 0 !important;
  border: 1px solid var(--dsh-border) !important;
  border-radius: var(--dsh-radius) !important;
  background: var(--dsh-card) !important;
  box-shadow: var(--dsh-shadow) !important;
  overflow: hidden !important;
}
.dsh-right .tab-wrapper {
  flex: 0 0 auto !important; height: auto !important;
  margin: 0 !important;
}
.dsh-right .tab-container[role="tablist"] {
  display: flex !important; align-items: center !important;
  gap: 24px !important; height: auto !important; min-height: 46px !important;
  padding: 0 20px !important;
  border-bottom: 1px solid var(--dsh-border) !important;
  overflow: visible !important;
}
.dsh-right .tab-container[role="tablist"]:after { display: none !important; }
.dsh-right .tab-container button[role="tab"] {
  height: 46px !important; margin: 0 !important; padding: 0 !important;
  background: transparent !important; border: none !important;
  border-bottom: 2px solid transparent !important; border-radius: 0 !important;
  color: var(--dsh-muted) !important;
  font-size: 13.5px !important; font-weight: 600 !important;
  box-shadow: none !important;
}
.dsh-right .tab-container button[role="tab"]:hover {
  background: transparent !important; color: var(--dsh-text) !important;
}
.dsh-right .tab-container button[role="tab"]::after { display: none !important; }
.dsh-right .tab-container button[role="tab"].selected {
  color: var(--dsh-accent) !important;
  border-bottom-color: var(--dsh-accent) !important;
}
.dsh-right .tabitem {
  flex: 1 1 auto !important;
  min-height: 0 !important; padding: 0 !important;
}
.dsh-right .tabitem > .column {
  display: flex !important; flex-direction: column !important;
  flex: 1 1 auto !important; min-height: 0 !important;
}
.dsh-right .block.scroll-area {
  flex: 1 1 auto !important; height: auto !important; min-height: 0 !important;
  padding: 0 !important;
  border: none !important; border-radius: 0 !important;
  background: transparent !important; box-shadow: none !important;
  overflow: auto !important;
}
.dsh-right .block.scroll-area > .html-container,
.dsh-right .block.scroll-area [data-testid="markdown-wrapper"] { padding: 16px 20px !important; }
.dsh-right .block.scroll-area > .html-container {
  min-height: 100% !important; box-sizing: border-box !important;
}
.dsh-meta-wrap .html-container { padding: 0 !important; min-height: 0 !important; }

/* 回复正文 */
.dsh-right .md { font-size: 14px; line-height: 1.75; color: var(--dsh-text) !important; }
.dsh-right .md em { color: var(--dsh-muted) !important; font-style: normal; }
.dsh-right .md p { margin: 0 0 10px; }
.dsh-right .md h1, .dsh-right .md h2, .dsh-right .md h3,
.dsh-right .md h4, .dsh-right .md h5, .dsh-right .md h6 {
  margin: 2px 0 8px; font-size: 14.5px; font-weight: 650;
}
.dsh-right .md ul, .dsh-right .md ol { margin: 0 0 10px; padding-left: 20px; }
.dsh-right .md li { margin: 2px 0; }
.dsh-right .md blockquote {
  margin: 0 0 12px; padding: 8px 12px;
  background: var(--dsh-accent-soft); border-left: 3px solid var(--dsh-accent);
  border-radius: 8px; color: var(--dsh-text);
}
.dsh-right .md code {
  background: var(--dsh-code-bg); border: 1px solid var(--dsh-border);
  border-radius: 6px; padding: 1px 5px; font-size: 12.5px;
}
.dsh-right .md pre {
  background: var(--dsh-code-bg); border: 1px solid var(--dsh-border);
  border-radius: 8px; padding: 10px 12px; overflow: auto;
}

/* ───────── 结果表格 ───────── */
.dsh-left .dsh-table {
  width: 100% !important; margin: 0 !important;
  border-collapse: separate !important; border-spacing: 0 !important;
  border: none !important; font-size: 13px; color: var(--dsh-text);
}
.dsh-left .dsh-table th {
  position: sticky; top: 0; z-index: 2;
  padding: 9px 12px !important; text-align: left; white-space: nowrap;
  background: var(--dsh-soft) !important; color: var(--dsh-muted) !important;
  font-size: 12px !important; font-weight: 600 !important; letter-spacing: .02em;
  border: none !important; border-bottom: 1px solid var(--dsh-border) !important;
}
.dsh-left .dsh-table td {
  padding: 9px 12px !important; white-space: nowrap;
  color: var(--dsh-text) !important;
  border: none !important; border-bottom: 1px solid var(--dsh-border) !important;
}
.dsh-left .dsh-table tbody tr:last-child td { border-bottom: none !important; }
.dsh-left .dsh-table tbody tr:hover td { background: var(--dsh-soft); }
.dsh-left .dsh-table td.num { text-align: right; font-variant-numeric: tabular-nums; }

/* ───────── 空态 / 加载态 ───────── */
.dsh-empty, .dsh-loading {
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 10px; flex: 1 1 auto; height: auto; min-height: 180px;
  color: var(--dsh-muted); font-size: 13.5px; text-align: center;
}
.dsh-empty:before {
  content: ""; width: 40px; height: 30px;
  border: 1.5px dashed var(--dsh-border-strong); border-radius: 8px;
}
.dsh-loading { flex-direction: row; gap: 10px; }
.dsh-spinner {
  width: 16px; height: 16px; flex: none;
  border: 2px solid var(--dsh-border-strong); border-top-color: var(--dsh-accent);
  border-radius: 50%; display: inline-block; animation: dsh-spin .7s linear infinite;
}
@keyframes dsh-spin { to { transform: rotate(360deg); } }

/* ───────── 工具轨迹 ───────── */
.dsh-trace { display: flex; flex-direction: column; gap: 10px; }
.dsh-step {
  padding: 10px 12px;
  background: var(--dsh-soft);
  border: 1px solid var(--dsh-border);
  border-radius: 10px;
}
.dsh-step-head {
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
}
.dsh-step-name {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px; font-weight: 600; color: var(--dsh-text);
}
.dsh-step pre {
  margin: 8px 0 0; padding: 10px 12px;
  background: var(--dsh-code-bg); border: 1px solid var(--dsh-border);
  border-radius: 8px; color: var(--dsh-text);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px; line-height: 1.55;
  white-space: pre-wrap; word-break: break-word;
}
.dsh-note { margin-top: 6px; color: var(--dsh-muted); font-size: 12px; }
.dsh-fail-step { color: var(--dsh-fail-fg); font-size: 13px; }
.dsh-badge {
  display: inline-flex; align-items: center; flex: none;
  padding: 1px 8px; border-radius: 999px;
  font-size: 11px; font-weight: 600; line-height: 1.7;
}
.dsh-ok { background: var(--dsh-ok-bg); color: var(--dsh-ok-fg); }
.dsh-fail { background: var(--dsh-fail-bg); color: var(--dsh-fail-fg); }

/* ───────── 运行信息 ───────── */
.dsh-meta {
  display: flex; flex-wrap: nowrap; gap: 6px; justify-content: flex-end;
  padding: 0 2px; color: var(--dsh-muted); font-size: 12px; white-space: nowrap;
}
.dsh-meta span {
  padding: 2px 10px; border-radius: 999px;
  background: var(--dsh-card); border: 1px solid var(--dsh-border);
}
/* 截断提示：由程序补，不依赖模型转述 */
.dsh-meta span.dsh-trunc {
  background: #fff8c5; border-color: #d4a72c; color: #9a6700; font-weight: 600;
}

/* ───────── 示例问题 ───────── */
.dsh-examples-title h4 {
  margin: 14px 0 2px !important; padding: 0 !important;
  color: var(--dsh-muted) !important;
  font-size: 13px !important; font-weight: 600 !important;
  letter-spacing: .02em;
}
.dsh-examples {
  display: grid !important; grid-template-columns: repeat(3, minmax(0, 1fr)) !important;
  gap: 10px !important;
}
.dsh-examples button {
  height: auto !important; min-height: 40px !important;
  padding: 8px 14px !important;
  border: 1px solid var(--dsh-border) !important; border-radius: 10px !important;
  background: var(--dsh-card) !important; color: var(--dsh-text) !important;
  font-size: 12.5px !important; font-weight: 500 !important;
  line-height: 1.45 !important; text-align: left !important;
  white-space: normal !important; box-shadow: none !important;
  transition: border-color .15s ease, color .15s ease, background .15s ease;
}
.dsh-examples button:hover {
  border-color: var(--dsh-accent) !important;
  background: var(--dsh-accent-soft) !important;
  color: var(--dsh-accent) !important;
}
"""


# ────────────────────────── 渲染工具 ──────────────────────────

def _inline(text: str) -> str:
    """转义 + 处理 **粗体**，用于表格单元格和普通段落。"""
    s = html.escape(text)
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)


def extract_first_table(md: str):
    """取出第一个 Markdown 表格块；没有就返回 None。"""
    block, blocks = [], []
    for line in md.splitlines():
        if line.strip().startswith("|"):
            block.append(line)
        else:
            if len(block) >= 2:
                blocks.append("\n".join(block))
            block = []
    if len(block) >= 2:
        blocks.append("\n".join(block))
    return blocks[0] if blocks else None


def strip_tables(md: str) -> str:
    """去掉 Markdown 表格块，保留其余文字（用于「回复」栏，避免和结果区重复）。"""
    out, skip = [], False
    for line in md.splitlines():
        if line.strip().startswith("|"):
            skip = True
            continue
        if skip:
            skip = False
            if not line.strip():
                continue          # 吞掉表格后面紧跟的空行
        out.append(line)
    text = "\n".join(out).strip()
    return re.sub(r"\n{3,}", "\n\n", text)


_NUM = re.compile(r"^[-+]?[\d,]+(?:\.\d+)?%?$")


def _render_table(rows) -> str:
    def cells(line):
        return [c.strip() for c in line.strip().strip("|").split("|")]

    header = cells(rows[0])
    body = [cells(r) for r in rows[2:]] if len(rows) > 2 else []
    th = "".join(f"<th>{_inline(c)}</th>" for c in header)
    trs = []
    for r in body:
        tds = "".join(
            f"<td class='num'>{_inline(c)}</td>" if _NUM.match(c) else f"<td>{_inline(c)}</td>"
            for c in r
        )
        trs.append(f"<tr>{tds}</tr>")
    return (f"<table class='dsh-table'><thead><tr>{th}</tr></thead>"
            f"<tbody>{''.join(trs)}</tbody></table>")


def _md_to_html(text: str) -> str:
    """极简 Markdown 渲染：表格、标题、粗体、段落。"""
    lines = text.splitlines()
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("|"):
            tbl = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                tbl.append(lines[i])
                i += 1
            out.append(_render_table(tbl))
            continue
        if line.startswith("#"):
            level = min(len(line) - len(line.lstrip("#")) + 2, 6)
            out.append(f"<h{level}>{_inline(line.lstrip('#').strip())}</h{level}>")
        elif line.strip():
            out.append(f"<p>{_inline(line)}</p>")
        i += 1
    return "".join(out)


def _render_left(answer: str) -> str:
    """左下结果区：卡片内嵌「结果」标题，只放表格。"""
    if not answer or not answer.strip():
        return _RESULT_EMPTY
    table = extract_first_table(answer)
    if table:
        body = _md_to_html(table)
    else:
        body = ("<div class='dsh-empty'>这次回答里没有表格，"
                "完整内容见右侧「回复」。</div>")
    return _with_result_head(body)


def _render_cache(cached: dict) -> str:
    """用缓存的结构化结果渲染表格（结果区与暂存区共用）。

    走 CSS 类而不是内联颜色：主题（深浅色）由样式表决定。
    """
    cols = cached.get("columns") or []
    rows = cached.get("rows") or []
    if not cols:
        return _EMPTY
    th = "".join(f"<th>{_inline(str(c))}</th>" for c in cols)
    trs = []
    for r in rows:
        tds = "".join(
            (f"<td class='num'>{_inline(str(v))}</td>"
             if isinstance(v, (int, float)) or _NUM.match(str(v))
             else f"<td>{_inline(str(v))}</td>")
            for v in r
        )
        trs.append(f"<tr>{tds}</tr>")
    return (f"<table class='dsh-table'><thead><tr>{th}</tr></thead>"
            f"<tbody>{''.join(trs)}</tbody></table>")


def _fmt_trace(tool_trace) -> str:
    if not tool_trace:
        return _EMPTY_TRACE

    parts = []
    for t in tool_trace:
        seq = html.escape(str(t.get("seq", "")))
        name = html.escape(str(t.get("tool", "")))
        ok = bool(t.get("ok"))
        badge = ("<span class='dsh-badge dsh-ok'>ok</span>" if ok
                 else f"<span class='dsh-badge dsh-fail'>"
                      f"{html.escape(str(t.get('error_type')))}</span>")

        args = t.get("args")
        if isinstance(args, str):
            try:
                args = json.loads(args.replace("'", '"'))
            except Exception:
                pass

        detail = ""
        if isinstance(args, dict):
            if args.get("sql"):
                detail = f"<pre>{html.escape(args['sql'])}</pre>"
            elif args.get("themes"):
                detail = (f"<div class='dsh-note'>themes: "
                          f"{html.escape(', '.join(map(str, args['themes'])))}</div>")
            elif args.get("table"):
                detail = (f"<div class='dsh-note'>table: "
                          f"{html.escape(str(args['table']))}</div>")
            elif args:
                detail = (f"<div class='dsh-note'>"
                          f"{html.escape(str(args)[:180])}</div>")

        parts.append(
            f"<div class='dsh-step'><div class='dsh-step-head'>"
            f"<span class='dsh-step-name'>{seq}. {name}</span>{badge}</div>"
            f"{detail}</div>"
        )

    return f"<div class='dsh-trace'>{''.join(parts)}</div>"


# ────────────────────────── 会话 / 暂存 状态 ──────────────────────────
# 单用户、单会话：状态放在模块级变量里，刷新页面不丢，重启进程即失。
# 暂存刻意独立于会话——「重置会话」不清它，只有「清空暂存」能清。

SESSION = AgentSession()
STASH = []                 # 每条：id / sql / columns / rows / total / truncated / role / title
_stash_seq = 0
_selected_id = None        # 「结果」区当前展示的 result_id（暂存按钮取它）
_clear_armed = False       # 「清空暂存」的二次确认

_CONV_EMPTY = ("<div class='dsh-empty'>还没有对话。"
               "提问后这里会按顺序保留每一轮的问答。</div>")
_CONV_LOADING = ("<div class='dsh-loading'>"
                 "<span class='dsh-spinner'></span>正在查询中……</div>")
_STASH_EMPTY = ("<div class='dsh-empty'>暂存是空的。"
                "在「结果」里点「暂存」把当前这张表收进来。</div>")
_EMPTY_HINT = ("<div class='dsh-meta dsh-meta-left'>"
               "<span class='dsh-trunc'>请先输入问题</span></div>")


# ────────────────────────── 渲染：对话流 ──────────────────────────

def _render_conversation(error=None) -> str:
    """右侧消息流：用户消息 + 助手消息，工具轨迹折在每条助手消息里。"""
    parts = []
    for r in SESSION.rounds:
        parts.append(
            "<div class='dsh-msg dsh-msg-user'>"
            "<div class='dsh-msg-role'>你</div>"
            f"<div class='dsh-msg-body'>{_inline(r.question)}</div>"
            "</div>")
        if r.answer:
            body = _md_to_html(r.answer)
        else:
            body = (f"<p class='dsh-fail-step'>"
                    f"{html.escape(r.error or '这一轮没有正常收尾')}</p>")
        trace_html = _fmt_trace(r.tool_trace)
        parts.append(
            "<div class='dsh-msg dsh-msg-bot'>"
            "<div class='dsh-msg-role'>助手</div>"
            f"<div class='dsh-msg-body'>{body}</div>"
            f"<div class='dsh-msg-meta'>{r.steps} 步 · {r.tokens:,} tokens</div>"
            f"<details class='dsh-fold'><summary>工具轨迹"
            f"（{len(r.tool_trace)} 次调用）</summary>{trace_html}</details>"
            "</div>")
    if error:
        parts.append("<div class='dsh-msg dsh-msg-bot'>"
                     f"<p class='dsh-fail-step'>运行出错：{html.escape(error)}</p></div>")
    return "".join(parts) or _CONV_EMPTY


# ────────────────────────── 渲染：暂存区 ──────────────────────────

def _next_stash_id() -> str:
    global _stash_seq
    _stash_seq += 1
    return f"s{_stash_seq}"


STASH_TABLE_ROWS = 5        # 展开时最多显示几行数据
SQL_PREVIEW_LEN = 68        # 收起态那行灰色 SQL 预览的长度


def _stash_title(it) -> str:
    """条目标题：用户备注优先，没备注就用 SQL 的第一行。"""
    if it.get("title"):
        return it["title"]
    return " ".join((it.get("sql") or "").split())


def _stash_table(result) -> str:
    """展开时的数据区：表头 + 最多 5 行 + 一行全「…」提示"这不是全部"。"""
    cols = result.get("columns") or []
    rows = (result.get("rows") or [])[:STASH_TABLE_ROWS]
    total = result.get("total") or 0
    th = "".join(f"<th>{_inline(str(c))}</th>" for c in cols)
    trs = []
    for r in rows:
        tds = "".join(
            (f"<td class='num'>{_inline(str(v))}</td>"
             if isinstance(v, (int, float)) or _NUM.match(str(v))
             else f"<td>{_inline(str(v))}</td>")
            for v in r)
        trs.append(f"<tr>{tds}</tr>")
    if total > len(rows):
        trs.append("<tr class='dsh-anymore'>"
                   + "".join("<td>…</td>" for _ in cols) + "</tr>")
    return (f"<table class='dsh-table'><thead><tr>{th}</tr></thead>"
            f"<tbody>{''.join(trs)}</tbody></table>")


def _render_stash() -> str:
    if not STASH:
        return _STASH_EMPTY
    parts = []
    for it in STASH:
        title = _stash_title(it)
        sql_one = " ".join((it.get("sql") or "").split())
        preview = (sql_one if len(sql_one) <= SQL_PREVIEW_LEN
                   else sql_one[:SQL_PREVIEW_LEN] + "…")
        # 灰字 SQL 预览永远渲染，没备注时用 CSS 隐藏（标题本身已经是 SQL，不重复）。
        # 这样改完备注只要去掉 untitled 标记，那一行就自然露出来，不用重画整个列表。
        named = bool(it.get("title"))
        cls = "dsh-st" if named else "dsh-st dsh-st-untitled"
        parts.append(
            f"<div class='{cls}' data-id='{html.escape(it['id'])}'>"
            "<div class='dsh-st-head'>"
            "<span class='dsh-st-caret'>▸</span>"
            "<div class='dsh-st-main'>"
            f"<div class='dsh-st-t1'>{_inline(title)}</div>"
            f"<div class='dsh-st-t2'>{html.escape(preview)}</div>"
            "</div>"
            f"<span class='dsh-st-count'>共 {it.get('total', 0)} 行</span>"
            "<button class='dsh-st-btn'>备注</button>"
            "<button class='dsh-st-menu'>▾</button>"
            "</div>"
            "<div class='dsh-st-body'>"
            f"<div class='dsh-st-data'>{_stash_table(it)}</div>"
            f"<div class='dsh-st-sql'>{html.escape(it.get('sql') or '')}</div>"
            "</div>"
            "</div>")
    return "".join(parts)


def _status(text: str) -> str:
    return f"<div class='dsh-status'>{html.escape(text)}</div>" if text else ""


# ────────────────────────── 交互 ──────────────────────────

def loading_state(question):
    """点「提问」后的第一帧：只有真的有问题才显示"正在查询中"。

    空输入直接停在当前状态并提示，否则会先闪一下加载态、再因为早期返回而
    卡在"正在查询中"（gr.update() 不会把加载文案覆盖掉）。
    """
    if not (question or "").strip():
        conv, table, _trunc, selector, _stash = state_view()
        return conv, table, _EMPTY_HINT, selector, ""
    return (_CONV_LOADING, _RESULT_LOADING, "", gr.update(), "")


def _selector_choices(results):
    """下拉项：查询 N · 用途 · 共 X 行 · SQL 片段（截 60 字），让人能认出是哪条查询。"""
    choices = []
    for r in results:
        sql = " ".join((r.get("sql") or "").split())
        if len(sql) > 60:
            sql = sql[:60] + "…"
        role = r.get("role") or "analysis"
        label = f"查询 {r['result_id']} · {role} · 共 {r.get('total', 0)} 行 · {sql}"
        choices.append((label, r["result_id"]))
    return choices


def _selector_choices_all():
    """结果下拉 = 轮次回溯器：**每轮只列一张表**（该轮声明为 display 的那条；
    模型没声明就退回该轮最后一条成功查询），最新一轮在前。

    暂存是另一码事：暂存解决"手工收藏 + 将来导出"，这里解决"往回翻对照"。
    analysis / verification 的中间查询不进来，避免把下拉塞满噪音。
    """
    choices = []
    for idx in range(len(SESSION.rounds), 0, -1):
        rnd = SESSION.rounds[idx - 1]
        r = pick_display(rnd.results)
        if r is None or get_result_by_id(r["result_id"]) is None:
            continue
        sql = " ".join((r.get("sql") or "").split())
        if len(sql) > 56:
            sql = sql[:56] + "…"
        tag = "" if (r.get("role") or "analysis") == "display" else " · 未声明 display"
        choices.append((f"第 {idx} 轮 · 共 {r.get('total', 0)} 行{tag} · {sql}",
                        r["result_id"]))
    return choices


def _pick_default(results):
    """默认展示哪一条：最后一个 display → 最后一个 analysis → 最后一次成功查询。

    与后端拼历史用的 session.pick_display 保持一致，避免"界面看到的"和
    "模型记住的"不是同一张表。
    """
    return pick_display(results)


def _trunc_html(result):
    """行数提示：只跟着当前选中的那条结果，不读全局状态。"""
    if not result:
        return ""
    total = result.get("total", 0)
    if result.get("truncated"):
        spans = [f"<span class='dsh-trunc'>当前查询共 {total} 行，"
                 f"Agent 仅分析前 {result.get('preview_count', 25)} 行</span>"]
    else:
        spans = [f"<span class='dsh-trunc'>当前查询共 {total} 行，已全部展示</span>"]
    if result.get("display_truncated"):
        spans.append(f"<span class='dsh-trunc'>界面只展示前 "
                     f"{len(result.get('rows') or [])} 行</span>")
    return f"<div class='dsh-meta dsh-meta-left'>{''.join(spans)}</div>"


def switch_result(result_id):
    """下拉切换：只换左侧表格与行数提示，不动会话与历史。"""
    global _selected_id
    _selected_id = result_id
    result = get_result_by_id(result_id) if result_id is not None else None
    if not result:
        return _NO_RESULT, ""
    return _render_cache(result), _trunc_html(result)


def state_view():
    """页面加载/刷新时按内存状态重画一次。

    状态在服务端内存里（刷新不丢、重启才丢），所以刷新后界面得跟着回到
    当前会话，而不是回到空页面。
    """
    results = SESSION.current_results()
    n_all = len(_selector_choices_all())
    if results:
        selected = get_result_by_id(_selected_id) if _selected_id else None
        selected = selected or pick_display(results)
        table = _render_cache(selected)
        trunc = _trunc_html(selected)
        selector = gr.update(choices=_selector_choices_all(),
                             value=(selected or {}).get("result_id"),
                             visible=n_all > 1)
    else:
        table, trunc = _RESULT_EMPTY, ""
        selector = gr.update(choices=_selector_choices_all(), value=None,
                             visible=n_all > 1)
    return (_render_conversation(), table, trunc, selector, _render_stash())


def ask(question, db_label):
    """一轮提问：跑 agent（带会话），把这一轮记进右侧消息流与左侧结果区。"""
    global _selected_id
    question = (question or "").strip()
    if not question:
        conv, table, _trunc, selector, _stash = state_view()
        return conv, table, _EMPTY_HINT, selector, ""

    db_key = "dirty" if "脏" in (db_label or "") else "clean"
    set_db(db_key)

    error = None
    try:
        result = run_agent(question, session=SESSION)
    except Exception as e:
        result = None
        error = f"{type(e).__name__}: {e}"

    conv_html = _render_conversation(error=error)
    if error or result is None:
        return conv_html, _NO_RESULT, "", gr.update(choices=[], value=None,
                                                    visible=False), ""

    results = result.get("results") or []
    if not results:
        _selected_id = None
        return (conv_html, _NO_RESULT, "",
                gr.update(choices=[], value=None, visible=False), "")

    selected = pick_display(results)
    _selected_id = selected.get("result_id")
    n_all = len(_selector_choices_all())
    selector = gr.update(choices=_selector_choices_all(),
                         value=_selected_id,
                         visible=n_all > 1)
    return (conv_html, _render_cache(selected),
            _trunc_html(selected),
            selector, "")


def stash_add():
    """把结果区当前这张表收进暂存。同一条不重复入库。"""
    global _clear_armed
    _clear_armed = False
    if _selected_id is None:
        return gr.update(), _status("结果区还没有查询，先提一个问题。")
    result = get_result_by_id(_selected_id)
    if not result:
        return gr.update(), _status("这条结果已经不在缓存里了，重新问一次吧。")

    key = (result.get("sql"), tuple(result.get("columns") or []),
           len(result.get("rows") or []), result.get("total"))
    for it in STASH:
        if it.get("_key") == key:
            return gr.update(), _status("这条已经暂存过了，没有重复添加。")

    item = SESSION.stash_snapshot(result)
    item["id"] = _next_stash_id()
    item["result_id"] = _selected_id
    item["_key"] = key
    STASH.append(item)
    return _render_stash(), _status(f"已暂存（当前共 {len(STASH)} 条）")


def stash_remove(stash_id) -> str:
    """从暂存里移出某条（不弹确认，需要的话再暂存回来）。返回提示文案。"""
    global _clear_armed
    _clear_armed = False
    for i, it in enumerate(STASH):
        if it["id"] == stash_id:
            STASH.pop(i)
            return f"已移出这一条（当前共 {len(STASH)} 条）。"
    return "没找到这条暂存。"


def stash_save_note(stash_id, note) -> str:
    """给暂存条目起用户自己的代称。空值不写入（避免把标题改没了）。"""
    text = (note or "").strip()
    if not text:
        return "备注不能为空，已保持原样。"
    for it in STASH:
        if it["id"] == stash_id:
            it["title"] = text
            return "备注已保存。"
    return "没找到这条暂存。"


def stash_apply(command):
    """页面里就地操作的回调：{"act": "remove"|"rename", "id": ..., "title": ...}。

    界面是乐观更新的（JS 已经先把文字改了/把卡片删了），所以这里不重画列表，
    只同步服务端状态并回一句提示。
    """
    global _clear_armed
    try:
        cmd = json.loads(command or "{}")
    except (TypeError, ValueError):
        return gr.update(), _status("")
    if not isinstance(cmd, dict):
        return gr.update(), _status("")
    _clear_armed = False
    act = (cmd.get("act") or "").strip()
    sid = cmd.get("id") or ""
    if act == "remove":
        return gr.update(), _status(stash_remove(sid))
    if act == "rename":
        return gr.update(), _status(stash_save_note(sid, cmd.get("title") or ""))
    return gr.update(), _status("")


def stash_clear():
    """清空暂存：第一次点只是提示，第二次才真清（清空后无法恢复）。"""
    global _clear_armed
    if not STASH:
        _clear_armed = False
        return gr.update(), _status("暂存本来就是空的。")
    if not _clear_armed:
        _clear_armed = True
        return (gr.update(),
                _status(f"再点一次「清空暂存」确认——将清掉 {len(STASH)} 条，且无法恢复。"))
    _clear_armed = False
    STASH.clear()
    return _render_stash(), _status("暂存已清空。")


def reset_session():
    """重置会话：清对话、清结果、清当前选择。**不动暂存**。"""
    global _selected_id, _clear_armed
    SESSION.clear()
    clear_query_results()
    _selected_id = None
    _clear_armed = False
    return ("", _CONV_EMPTY, _RESULT_EMPTY, "",
            gr.update(choices=[], value=None, visible=False),
            _status("会话已重置；暂存保留。"))


def _initial_view():
    """构造界面时的初始值：直接从内存状态取，保证一打开就是当前会话（而不是空页）。"""
    results = SESSION.current_results()
    selected = get_result_by_id(_selected_id) if _selected_id else None
    if selected is None and results:
        selected = pick_display(results)
    n_all = len(_selector_choices_all())
    return (
        _render_conversation(),
        _render_cache(selected) if selected else _RESULT_EMPTY,
        _trunc_html(selected) if selected else "",
        (selected or {}).get("result_id"),
        n_all > 1,
        _render_stash(),
    )


def build():
    (init_conv, init_table, init_trunc, init_sel_value, init_sel_visible,
     init_stash) = _initial_view()
    with gr.Blocks(title="Data Analyst Agent") as demo:
        with gr.Row(equal_height=True, elem_classes=["dsh-header-row"]):
            with gr.Column(scale=4, min_width=380):
                gr.HTML(
                    "<div class='dsh-header'>"
                    "<div class='dsh-title'>Data Analyst Agent</div>"
                    "<div class='dsh-sub'>基于 DeepSeek Function Calling 的自然语言数据分析："
                    "由模型自己决定查哪些表、写什么 SQL。支持同一会话内追问。</div>"
                    "</div>",
                    elem_classes=["dsh-header-wrap"],
                )
            with gr.Column(scale=2, min_width=220):
                db = gr.Radio(
                    choices=["干净库", "脏库"],
                    value="干净库",
                    show_label=False,
                    container=False,
                    elem_classes=["pill-radio"],
                )

        with gr.Row(equal_height=False):
            # ── 左侧：输入 + 结果卡片（Tab：结果 / 暂存） ──
            with gr.Column(scale=3, elem_classes=["dsh-left"]):
                question = gr.Textbox(
                    label="提问",
                    placeholder="例如：九月都卖出去啥了？",
                    lines=5,
                    max_lines=5,
                    elem_classes=["dsh-input"],
                )
                with gr.Row(elem_classes=["dsh-actions"]):
                    clear = gr.Button("清空", size="sm", scale=0)
                    reset = gr.Button("重置会话", size="sm", scale=0)
                    submit = gr.Button("提问", variant="primary", size="sm", scale=0)

                with gr.Tabs(elem_classes=["dsh-result-tabs"]):
                    with gr.Tab("结果"):
                        # 行数提示和「暂存」按钮并成一行，左边提示、右边按钮
                        with gr.Row(elem_classes=["dsh-card-head-row"]):
                            with gr.Column(scale=8, min_width=0):
                                trunc = gr.HTML(init_trunc,
                                                elem_classes=["dsh-trunc-wrap"])
                            with gr.Column(scale=1, min_width=86):
                                stash_btn = gr.Button("暂存", size="sm")
                        selector = gr.Dropdown(
                            show_label=False,
                            choices=_selector_choices_all(),
                            value=init_sel_value,
                            visible=init_sel_visible,
                            interactive=True,
                            elem_classes=["dsh-selector"],
                        )
                        left = gr.HTML(init_table, elem_classes=["scroll-area"])
                    with gr.Tab("暂存"):
                        with gr.Row(elem_classes=["dsh-actions"]):
                            stash_clear_btn = gr.Button("清空暂存", size="sm", scale=0)
                        stash_status = gr.HTML("")
                        stash_html = gr.HTML(init_stash, elem_classes=["scroll-area"])
                        # 这两个不出现在界面上：条目里的按钮通过一小段 JS 把指令写进来
                        stash_cmd = gr.Textbox(value="", elem_id="dsh-stash-cmd",
                                               elem_classes=["dsh-hidden"])
                        stash_go = gr.Button("go", elem_id="dsh-stash-go",
                                             elem_classes=["dsh-hidden"])

            # ── 右侧：完整对话流 ──
            with gr.Column(scale=2, elem_classes=["dsh-right"]):
                conv = gr.HTML(init_conv, elem_classes=["scroll-area"])

        gr.Markdown("#### 试试这些", elem_classes=["dsh-examples-title"])
        with gr.Row(elem_classes=["dsh-examples"]):
            for ex in EXAMPLES:
                gr.Button(ex, size="sm").click(lambda x=ex: x, outputs=question)

        _OUTS = [conv, left, trunc, selector, stash_status]
        submit.click(loading_state, inputs=[question], outputs=_OUTS) \
              .then(ask, inputs=[question, db], outputs=_OUTS)
        question.submit(loading_state, inputs=[question], outputs=_OUTS) \
                .then(ask, inputs=[question, db], outputs=_OUTS)

        selector.change(switch_result, inputs=[selector], outputs=[left, trunc])

        # 清空：只清输入框
        clear.click(lambda: "", outputs=[question])

        # 重置会话：清对话与结果，保留暂存
        reset.click(reset_session,
                    outputs=[question, conv, left, trunc, selector, stash_status])

        # 暂存
        stash_btn.click(stash_add, outputs=[stash_html, stash_status])
        stash_clear_btn.click(stash_clear, outputs=[stash_html, stash_status])
        # 条目里的「备注 / ▾ → 移除」由页面 JS 写指令进来再点这个隐藏按钮
        stash_go.click(stash_apply, inputs=[stash_cmd],
                       outputs=[stash_html, stash_status])

        # 页面加载/刷新：按内存状态重画（刷新不丢会话与暂存），顺带装好页面脚本
        demo.load(state_view, js=STASH_JS,
                  outputs=[conv, left, trunc, selector, stash_html])

    return demo


# 暂存条目里的就地操作（展开/改名/移除）走这段页面脚本：
# Gradio 的组件做不了"点一下就原地变输入框"，所以按钮点击在这里处理，
# 需要落库的动作（改名、移除）通过隐藏的 Textbox + 隐藏 Button 回传。
# 全部集中在这一个字符串里，Gradio 升级导致失效时只改这里。
STASH_JS = r"""
() => {
  if (window.__dshStashReady) return;
  window.__dshStashReady = true;

  const send = (payload) => {
    const el = document.querySelector('#dsh-stash-cmd textarea, #dsh-stash-cmd input');
    const go = document.querySelector('#dsh-stash-go');
    if (!el || !go) return;
    const Proto = (el.tagName === 'TEXTAREA') ? HTMLTextAreaElement : HTMLInputElement;
    const setter = Object.getOwnPropertyDescriptor(Proto.prototype, 'value').set;
    setter.call(el, JSON.stringify(payload));
    el.dispatchEvent(new Event('input', { bubbles: true }));
    setTimeout(() => go.click(), 60);
  };

  const finish = (btn, save) => {
    const st = btn.closest('.dsh-st');
    if (!st) return;
    const input = st.querySelector('.dsh-t1-edit');
    const old = st.querySelector('.dsh-st-t1');
    btn.dataset.editing = '';
    btn.textContent = '备注';
    if (!input) return;
    const v = (input.value || '').trim();
    const t1 = document.createElement('div');
    t1.className = 'dsh-st-t1';
    t1.textContent = v || (old ? old.textContent : '');
    input.replaceWith(t1);
    if (save && v) {
      st.classList.remove('dsh-st-untitled');
      send({ act: 'rename', id: st.dataset.id, title: v });
    }
  };

  document.addEventListener('click', (ev) => {
    const caret = ev.target.closest('.dsh-st-caret');
    if (caret) { caret.closest('.dsh-st').classList.toggle('open'); return; }

    const menuBtn = ev.target.closest('.dsh-st-menu');
    if (menuBtn) {
      const st = menuBtn.closest('.dsh-st');
      const old = st.querySelector('.dsh-menu-pop');
      if (old) { old.remove(); return; }
      const pop = document.createElement('div');
      pop.className = 'dsh-menu-pop';
      const rm = document.createElement('button');
      rm.textContent = '移除';
      rm.onclick = () => { send({ act: 'remove', id: st.dataset.id }); st.remove(); };
      pop.appendChild(rm);
      st.appendChild(pop);
      return;
    }

    const btn = ev.target.closest('.dsh-st-btn');
    if (!btn) { 
      const open = document.querySelector('.dsh-menu-pop');
      if (open) open.remove();
      return;
    }
    const st = btn.closest('.dsh-st');
    if (!st) return;
    if (btn.dataset.editing === '1') { finish(btn, true); return; }
    const t1 = st.querySelector('.dsh-st-t1');
    if (!t1) return;
    const input = document.createElement('input');
    input.className = 'dsh-t1-edit';
    input.value = t1.textContent;
    t1.replaceWith(input);
    input.focus(); input.select();
    btn.dataset.editing = '1';
    btn.textContent = '确定';
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); finish(btn, true); }
      if (e.key === 'Escape') { finish(btn, false); }
    });
  });
}
"""


# 多轮 / 暂存新增的样式；老样式仍在 CSS 里，等前端统一整理
EXTRA_CSS = """
.dsh-card-head-row { align-items: center !important; gap: 8px !important;
  margin-bottom: 4px; }
.dsh-card-head-row .dsh-trunc-wrap { margin: 0 !important; }
.dsh-card-head-row button { width: 100% !important; }
.dsh-selector .wrap-inner { padding-right: 30px !important; }
.dsh-selector input { padding-right: 28px !important; min-width: 0 !important;
  text-overflow: ellipsis; }
.dsh-right .block.scroll-area {
  background: var(--dsh-card) !important;
  border: 1px solid var(--dsh-border) !important;
  border-radius: var(--dsh-radius) !important;
  height: var(--dsh-result-h) !important;
  box-shadow: var(--dsh-shadow) !important;
}
.dsh-result-tabs .block.scroll-area { height: var(--dsh-result-h) !important; }
.dsh-msg { padding: 10px 0; border-bottom: 1px dashed var(--dsh-border); }
.dsh-msg:last-child { border-bottom: none; }
.dsh-msg-role { font-size: 11px; font-weight: 600; color: var(--dsh-muted);
  letter-spacing: .5px; margin-bottom: 2px; }
.dsh-msg-body { font-size: 13.5px; line-height: 1.7; color: var(--dsh-text); }
.dsh-msg-user .dsh-msg-body { background: var(--dsh-accent-soft);
  border-radius: 8px; padding: 6px 10px; }
.dsh-msg-meta { font-size: 11.5px; color: var(--dsh-muted); margin-top: 4px; }
.dsh-fold { margin-top: 6px; }
.dsh-fold summary { font-size: 12px; color: var(--dsh-muted); cursor: pointer; }
.dsh-hidden { display: none !important; }
.dsh-st { position: relative; border: 1px solid var(--dsh-border); border-radius: 10px;
  background: var(--dsh-card); margin-bottom: 10px; }
.dsh-st-head { display: flex; align-items: center; gap: 8px;
  padding: 8px 10px 8px 12px; min-height: 46px; }
.dsh-st-caret { flex: 0 0 18px; width: 18px; text-align: center; font-size: 13px;
  color: var(--dsh-muted); cursor: pointer; user-select: none;
  transition: transform .15s; }
.dsh-st.open .dsh-st-caret { transform: rotate(90deg); }
.dsh-st-main { flex: 1 1 auto; min-width: 0; }
.dsh-st-t1 { font-size: 13px; font-weight: 600; color: var(--dsh-text);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; cursor: pointer; }
.dsh-st-t2 { margin-top: 1px; font-size: 11.5px; color: var(--dsh-muted);
  font-family: ui-monospace, Consolas, monospace; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }
/* 没起名字时标题就是 SQL，灰字预览藏起来；改完备注会去掉这个类，它就露出来 */
.dsh-st-untitled .dsh-st-t2 { display: none; }
.dsh-st-count { flex: 0 0 auto; font-size: 11.5px; color: var(--dsh-muted);
  background: var(--dsh-soft); border: 1px solid var(--dsh-border);
  border-radius: 999px; padding: 1px 8px; }
.dsh-st-btn { flex: 0 0 auto; font-size: 12px; padding: 3px 10px; border-radius: 7px;
  border: 1px solid var(--dsh-border-strong); background: var(--dsh-card);
  color: var(--dsh-muted); cursor: pointer; }
.dsh-st-btn:hover { color: var(--dsh-accent); border-color: var(--dsh-accent); }
.dsh-st-menu { flex: 0 0 auto; width: 28px; height: 28px; padding: 0; font-size: 15px;
  line-height: 1; border: 1px solid transparent; border-radius: 7px;
  background: transparent; color: var(--dsh-muted); cursor: pointer; }
.dsh-st-menu:hover { background: var(--dsh-soft); color: var(--dsh-text); }
.dsh-t1-edit { flex: 1 1 auto; min-width: 0; font-size: 13px; font-weight: 600;
  padding: 2px 8px; border-radius: 7px; border: 1px solid var(--dsh-accent);
  background: var(--dsh-card); color: var(--dsh-text); outline: none; }
.dsh-st-body { display: none; border-top: 1px solid var(--dsh-border);
  height: 300px; overflow: hidden; border-radius: 0 0 10px 10px; }
.dsh-st.open .dsh-st-body { display: flex; flex-direction: column; }
.dsh-st-data { flex: 7 1 0; min-height: 0; overflow: auto; }
.dsh-st-sql { flex: 3 1 0; min-height: 0; overflow: auto;
  border-top: 1px solid var(--dsh-border); background: var(--dsh-code-bg);
  font-family: ui-monospace, Consolas, monospace; font-size: 11.5px; line-height: 1.5;
  padding: 7px 10px; white-space: pre-wrap; word-break: break-all;
  color: var(--dsh-text); }
.dsh-st-data .dsh-table { width: 100%; }
.dsh-st-data .dsh-table th { position: sticky; top: 0; z-index: 1; }
.dsh-st-data .dsh-table th, .dsh-st-data .dsh-table td { padding: 4px 10px; }
/* 省略号行钉在底部：数据滚到哪它都在，随时提醒"没显示全" */
.dsh-anymore td { position: sticky; bottom: 0; background: var(--dsh-card);
  color: var(--dsh-muted); text-align: center; letter-spacing: 2px;
  box-shadow: 0 -1px 0 var(--dsh-border); }
.dsh-menu-pop { position: absolute; right: 10px; top: 46px; z-index: 20;
  background: var(--dsh-card); border: 1px solid var(--dsh-border); border-radius: 9px;
  box-shadow: 0 8px 24px rgba(17,24,39,.14); padding: 4px; min-width: 104px; }
.dsh-menu-pop button { display: block; width: 100%; text-align: left; font-size: 12.5px;
  padding: 6px 10px; border: none; background: transparent; color: #c0392b;
  border-radius: 6px; cursor: pointer; }
.dsh-menu-pop button:hover { background: var(--dsh-soft); }
.dsh-status { font-size: 12.5px; color: var(--dsh-accent); padding: 2px 2px 6px; }
"""


if __name__ == "__main__":
    # 本地默认只绑本机；平台（魔搭等）通过环境变量指定 host/port
    _host = os.getenv("GRADIO_SERVER_NAME", "127.0.0.1")
    _port = int(os.getenv("GRADIO_SERVER_PORT", os.getenv("PORT", "7860")))
    build().queue(default_concurrency_limit=1).launch(
        server_name=_host, server_port=_port,
        theme=gr.themes.Soft(), css=CSS + EXTRA_CSS)
