"""Public run failures come from a finite catalog, never arbitrary upstream text."""

MESSAGES = {
    "budget_exhausted:max_llm_tokens": "本次运行的模型请求与上下文保守用量预算已达上限，已停止执行。此前成功读取的数据仍保留，系统不会自动重试。",
    "budget_exhausted:max_turns": "本次运行已达到模型调用次数上限，已停止执行。此前成功读取的数据仍保留。",
    "budget_exhausted:max_tool_calls": "本次运行已达到工具调用次数上限，已停止执行。此前成功读取的数据仍保留。",
    "budget_exhausted:wall_seconds": "本次运行已达到执行时间上限，已停止执行。此前成功读取的数据仍保留。",
    "budget_exhausted:validation_campaign_exhausted": "本次验收的累计额度已用尽，已停止执行，不会自动重试。",
    "budget_exhausted:run_finished": "该运行已经结束，不能继续追加调用。",
    "run_failed": "本次运行执行失败，具体原因暂不可用。此前已产生的结果仍可查看，请按运行编号排查。",
}


def public_failure(data):
    if data.get("status") != "failed":
        return {}
    code = data.get("error")
    if not isinstance(code, str) or code not in MESSAGES:
        code = data.get("error_code")
    if not isinstance(code, str) or code not in MESSAGES:
        code = "run_failed"
    return {"error_code": code, "error_message": MESSAGES[code]}
