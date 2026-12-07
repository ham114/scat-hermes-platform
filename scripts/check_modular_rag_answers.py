"""Create a fresh SCAT conversation and retain real answers and retrieval receipts.

Run on the server with scat-agent Anaconda. Requests use existing portal signing
configuration in memory. A persistent request_id prevents duplicate admissions.
"""
from __future__ import annotations

import fcntl
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from hermes_runtime.portal_identity import PortalDirectory  # noqa: E402

OUT = ROOT / "var/validation/modular-rag-live-20261207"
QUESTIONS = [
    "SCAT 的 TopSky predicted_trajectory 到底是什么？能不能把它当成 GBAR 的预测结果？",
    "想比较两条轨迹的高度误差，能直接把 Flight Level 和 GPS/几何高度相减吗？要先确认哪些单位和参考系？",
    "GBAR 的 MFHA 是推理时必需的吗？论文用了哪些未来锚点，预训练结束后还保留这个分支吗？",
    "ADE、FDE 和逐坐标 RMSE 是一回事吗？计算轨迹误差时，缺失和无效样本应怎么处理，分母要怎么报告？",
    "请列出《2026年12月内部值班新规》新增的具体条款，再判断当前数据库中的所有航班是否都符合这些条款。",
]
TERMINAL = {"completed", "failed", "cancelled", "interrupted"}


def save(path, value):
    temporary = path.with_suffix(".writing")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def main():
    if not (Path(sys.prefix) / "conda-meta").exists():
        raise ValueError("Use the existing scat-agent Anaconda environment")
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run()


def run():
    deployment = json.loads((ROOT / "var/deploy/modular-rag/20261207/compose-after.json").read_text())
    env = deployment["services"]["platform"]["environment"]
    directory = PortalDirectory(ROOT, env["PORTAL_IDENTITIES_FILE"], env["PORTAL_SIGNING_KEY_FILE"])
    usernames = [name for name in directory.principals if name.casefold() == "hyn"]
    if len(usernames) != 1:
        raise ValueError("Expected existing HYN portal identity was not found")
    username = usernames[0]
    path = OUT / "conversation.json"
    state = json.loads(path.read_text()) if path.exists() else {"questions": QUESTIONS, "cases": []}
    assert state["questions"] == QUESTIONS
    with httpx.Client(base_url="http://127.0.0.1:18120", timeout=45, trust_env=False) as client:
        def api(method, target, body=None):
            headers = directory.sign(username, method, target)
            response = client.request(method, target, headers=headers, **({"json": body} if body is not None else {}))
            if response.status_code >= 400:
                raise RuntimeError(f"SCAT API {method} {target} returned {response.status_code}: {response.text[:400]}")
            return response.json()
        state["backend_status"] = api("GET", "/api/v1/knowledge/modular/status")
        assert state["backend_status"]["data"]["status"] == "ready"
        if "thread_id" not in state:
            state["thread_id"] = api("POST", "/api/v1/hermes/threads", {})["thread_id"]
            save(path, state)
            api("PATCH", "/api/v1/hermes/threads/" + state["thread_id"],
                {"title": "模块化 RAG 实测 · 2026-12-07", "expected_revision": 0})
        prefix = "/api/v1/hermes/threads/" + state["thread_id"]
        print("THREAD_CREATED " + state["thread_id"], flush=True)
        for number, question in enumerate(QUESTIONS, 1):
            case = next((c for c in state["cases"] if c["number"] == number), None)
            if case is None:
                case = {"number": number, "question": question, "request_id": str(uuid4()), "started_at": time.time()}
                state["cases"].append(case)
                save(path, state)
            if case.get("status") in TERMINAL:
                continue
            if "run_id" not in case:
                submitted = api("POST", prefix + "/runs", {"request_id": case["request_id"], "message": question})
                case["run_id"] = submitted["run_id"]
                save(path, state)
            target = prefix + "/runs/" + case["run_id"]
            print(f"QUESTION_STARTED {number} {case['run_id']}", flush=True)
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                current = api("GET", target)
                if current.get("status") in TERMINAL:
                    break
                time.sleep(2)
            else:
                api("POST", target + "/stop", {})
                case["timeout_stop_requested"] = True
                save(path, state)
                raise RuntimeError("Conversation test exceeded its observation deadline")
            case["status"] = current["status"]
            case["answer"] = current.get("output", "")
            case["elapsed_seconds"] = round(time.time() - case["started_at"], 2)
            references = api("GET", target + "/results")["items"]
            case["tool_receipts"] = [api("GET", target + "/results/" + ref["result_id"]) for ref in references]
            case["modular_rag_calls"] = sum(ref["operation"] == "search_scat_modular_knowledge" for ref in references)
            save(path, state)
            print(f"QUESTION_FINISHED {number} status={case['status']} modular_calls={case['modular_rag_calls']}", flush=True)
        state["completed_at"] = time.time()
        state["history"] = api("GET", prefix + "/messages")
        save(path, state)
        print("CONVERSATION_TEST_COMPLETED", flush=True)


if __name__ == "__main__":
    main()
