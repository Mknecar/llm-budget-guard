# llm-budget-guard

给本地 Python 程序加一道月度预算检查。多个工作线程共用一份 SQLite 账本，发请求之前先占用预计最高费用，收到用量后按实际费用结算。只存随机票号、月份和金额，库本身不联网。

## 最小示例

Python 3.10+，将 `llm_budget_guard.py` 放在程序旁即可。所有金额都用整数，1 个货币单位等于 10 亿纳单位。每百万 token 收费 2 元，对应每 token 2000 纳元。示例价格完全虚构，请根据自己的计费规则配置。

```python
from datetime import datetime, timedelta, timezone
from llm_budget_guard import Ledger, Rates, Usage, at_hour, BudgetExceeded

tz = timezone(timedelta(hours=8))
ledger = Ledger("budget.sqlite", limit=50 * 10**9, tz=tz)
rates = at_hour(datetime.now(tz).hour, start=8, end=22,
                peak=Rates(input=2000, output=8000, cached=500),
                offpeak=Rates(input=1000, output=4000, cached=250))
try:
    ticket = ledger.reserve(rates.cost(Usage(inputs=3000, outputs=1000)))
except BudgetExceeded:
    print("本月余额不足，跳过请求")
else:
    # 用模拟响应演示。实际请求放在成功预留后。
    usage = Usage.deepseek({"prompt_tokens": 2400, "completion_tokens": 250,
                            "prompt_cache_hit_tokens": 400})
    ledger.settle(ticket, rates.cost(usage))
    print(ledger.summary())
```

## 计量与对账

- `Rates` 依次接收普通输入、输出、缓存命中的单价。固定单价可直接用 `Rates`。峰时区间含起点、不含终点，允许跨午夜。
- `Usage.deepseek` 接受示例形式的 usage 字典。也可传入 `Usage.gemini({"promptTokenCount": 100, "candidatesTokenCount": 50, "thoughtsTokenCount": 20, "cachedContentTokenCount": 10})`，按 90 个普通输入、10 个缓存输入、70 个输出计算。适配器假设缓存包含在输入里，思考量与候选输出分开。请先核对实际字段，缺少可选字段按零处理。阶梯费率、工具费和缓存存储费需另算。
- 预留时应覆盖输入上限和实际设置的最大生成量。低估时仍记录超额，余额可为负，后续预留会被拒绝。它无法限制绕过账本的调用。
- 请求明确未计费时用 `ledger.settle(ticket, 0)` 释放。超时或崩溃后先查 `ledger.pending()`，核实账单再结算。重复提交相同金额安全，不同金额会报错。
- 用 `ledger.summary("2026-01")` 查看指定月份的已花费、待结算和余额。跨月结算归入预留月份。共享同一数据库的进程须自行保持预算、时区和币种一致，默认使用 UTC。使用本地磁盘，金额及汇总须在 SQLite 有符号 64 位整数范围内。

## 测试

运行 `python -m unittest -v`。测试用临时数据库和模拟响应，覆盖并发争用、重复结算、跨月恢复、超额、峰谷时段与两种用量格式。
