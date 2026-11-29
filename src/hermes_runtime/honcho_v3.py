"""Deployed Honcho 3.2 HTTP contract; no independent semantic preference store."""

from urllib.parse import urlsplit

import httpx

from hermes_runtime.honcho_memory import HonchoClient


class HonchoV3Client(HonchoClient):
    def __init__(self, base_url, signing_key, *, transport=None):
        url = urlsplit(base_url)
        if (
            url.scheme != "http"
            or url.hostname != "127.0.0.1"
            or url.path
            or url.query
            or url.fragment
            or url.username
        ):
            raise ValueError("honcho_requires_private_origin")
        self.signing = signing_key
        self.http = httpx.AsyncClient(
            base_url=base_url + "/v3",
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(30, connect=2),
        )

    async def ensure(self, workspace, session):
        await self.request("POST", "/workspaces", workspace, json={"id": workspace})
        prefix = "/workspaces/" + workspace
        for peer in ("user", "main", "plot_ds", "review_qwen"):
            await self.request("POST", prefix + "/peers", workspace, json={"id": peer})
        await self.request(
            "POST",
            prefix + "/sessions",
            workspace,
            json={
                "id": session,
                "peers": {
                    peer: {"observe_me": peer == "user", "observe_others": False}
                    for peer in ("user", "main", "plot_ds", "review_qwen")
                },
            },
        )

    async def pages(self, path, workspace, body=None):
        page = 1
        while True:
            value = (
                await self.request(
                    "POST", path, workspace, params={"page": page, "size": 100}, json=body or {}
                )
            ).json()
            yield from_page(value)
            if page >= value.get("pages", 1):
                break
            page += 1

    async def messages(self, workspace, session):
        items = []
        async for page in self.pages(
            f"/workspaces/{workspace}/sessions/{session}/messages/list", workspace
        ):
            items.extend(page)
        return items

    async def ingest(self, workspace, session, event):
        await self.ensure(workspace, session)
        peer = (
            event["actor"]
            if event["actor"] in {"user", "main", "plot_ds", "review_qwen"}
            else "main"
        )
        value = (
            await self.request(
                "POST",
                f"/workspaces/{workspace}/sessions/{session}/messages",
                workspace,
                json={
                    "messages": [
                        {
                            "peer_id": peer,
                            "content": event["content"],
                            "metadata": {
                                "scat_event_id": event["event_id"],
                                "content_sha": event["content_sha"],
                                "kind": event["kind"],
                                "target_artifact_id": event.get("target_artifact_id"),
                                "task_id": event.get("task_id"),
                                "request_id": event.get("request_id"),
                            },
                        }
                    ]
                },
            )
        ).json()
        return value[0]

    async def find_event(self, workspace, session, event):
        try:
            rows = await self.messages(workspace, session)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise
        matches = [
            r for r in rows if r.get("metadata", {}).get("scat_event_id") == event["event_id"]
        ]
        if len(matches) != 1:
            return None
        row = matches[0]
        peer = (
            event["actor"]
            if event["actor"] in {"user", "main", "plot_ds", "review_qwen"}
            else "main"
        )
        if row["content"] != event["content"] or row["peer_id"] != peer:
            raise ValueError("honcho_event_collision")
        return row

    async def turn_context(self, workspace, session):
        await self.ensure(workspace, session)
        prefix = "/workspaces/" + workspace
        session_value = (
            await self.request(
                "GET",
                prefix + "/sessions/" + session + "/context",
                workspace,
                params={"peer_target": "user"},
            )
        ).json()
        # Honcho defaults to an exhaustive session message replay. The unified
        # coordinator already supplies recent events and authenticated archive
        # reads; reinserting that replay would duplicate unbounded old history.
        # Keep Honcho's summary, peer representation/card and source metadata.
        session_value = dict(session_value)
        messages = session_value.pop("messages", [])
        session_value["message_history"] = {
            "included": False,
            "available": True,
            "count": len(messages) if isinstance(messages, list) else None,
            "read_via": "memory_control.read_events",
        }
        peer_value = (await self.request("GET", prefix + "/peers/user/context", workspace)).json()
        conclusions = await self.conclusions(workspace)
        return {"session": session_value, "peer": peer_value, "conclusions": conclusions}

    async def conclusions(self, workspace):
        rows = []
        async for page in self.pages(
            "/workspaces/" + workspace + "/conclusions/list",
            workspace,
            {"filters": {"observer": "user", "observed": "user"}},
        ):
            rows.extend(page)
        return rows

    async def exists(self, workspace):
        async for page in self.pages("/workspaces/list", workspace):
            if any(row["id"] == workspace for row in page):
                return True
        return False

    async def remember(self, workspace, session, content):
        await self.ensure(workspace, session)
        rows = (
            await self.request(
                "POST",
                "/workspaces/" + workspace + "/conclusions",
                workspace,
                json={
                    "conclusions": [
                        {
                            "content": content,
                            "observer_id": "user",
                            "observed_id": "user",
                            "session_id": session,
                        }
                    ]
                },
            )
        ).json()
        return rows[0]

    async def ask(self, workspace, query):
        return (
            await self.request(
                "POST",
                f"/workspaces/{workspace}/peers/user/chat",
                workspace,
                json={"query": query, "include_evidence": True, "stream": False},
                timeout=120,
            )
        ).json()


def from_page(value):
    return value["items"]
