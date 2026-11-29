"""The main agent's generic, run-bound Honcho control; no model-owned identity."""

import json

from hermes_runtime.task_bridge import TaskToolBridge

MEMORY_TOOLS = {"memory_control"}


class MemoryBridge(TaskToolBridge):
    def finish_session(self, session_id):
        with self._lock:
            self._sessions.pop(session_id, None)

    def schemas(self):
        return [
            {
                "name": "memory_control",
                "description": "查询/明确记住/更正/撤销通用Honcho记忆。普通绘图不额外提取；已自动逐轮召回。"
                "只有用户当前原话明确要求长期记住/更正/撤销才写操作，source_event_id使用当前快照user_event_id，"
                "不能用引用、助手自述或任务brief授权。保留完整自然语言条件。targets只能引用该用户实际Honcho结论ID。"
                "read_events用于按来源补读较早会话；ask仅在需要补查时调用，返回真实回执和新共同版本。"
                "unknown需要核实，不重复新建操作或声称已保存。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "operation": {
                            "type": "string",
                            "enum": [
                                "remember",
                                "correct",
                                "forget_one",
                                "ask",
                                "read_events",
                                "reconcile",
                            ],
                        },
                        "source_event_id": {"type": "string"},
                        "targets": {"type": "array", "items": {"type": "string"}},
                        "query": {"type": "string"},
                        "before": {"type": "integer"},
                        "operation_id": {"type": "string"},
                    },
                    "required": ["operation"],
                },
            }
        ]

    def handler(self, name):
        if name not in MEMORY_TOOLS:
            raise ValueError("unknown_memory_tool")

        def invoke(args, *, session_id="", **kwargs):
            with self._lock:
                trusted = self._sessions.get(session_id)
            if trusted is None:
                return json.dumps(
                    {"status": "forbidden", "error": "trusted_memory_context_required"}
                )
            return json.dumps(
                self._invoke(
                    {
                        "operation": "memory_control",
                        "arguments": args,
                        "scope": trusted[0],
                        "source_run_id": trusted[1],
                    }
                ),
                ensure_ascii=False,
            )

        return invoke
