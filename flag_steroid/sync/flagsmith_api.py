"""Thin httpx client for the Flagsmith Management API. Auth = master Api-Key or the demo bootstrap's Token."""
from __future__ import annotations

from typing import Any

import httpx

from ..config import settings


class Flagsmith:
    def __init__(self, base: str | None = None, headers: dict[str, str] | None = None, timeout: float = 15.0):
        s = settings()
        self.base = (base or s.flagsmith_api_url).rstrip("/") + "/api/v1"
        self.c = httpx.AsyncClient(base_url=self.base, headers={**(headers if headers is not None else s.auth_header()),
                                                                 "content-type": "application/json"}, timeout=timeout)

    async def aclose(self) -> None:
        await self.c.aclose()

    async def get(self, path: str, **params: Any) -> Any:
        r = await self.c.get(path, params=params)
        r.raise_for_status()
        return r.json()

    async def post(self, path: str, json: Any = None, raise_: bool = True) -> httpx.Response:
        r = await self.c.post(path, json=json)
        if raise_:
            r.raise_for_status()
        return r

    async def patch(self, path: str, json: Any) -> httpx.Response:
        r = await self.c.patch(path, json=json)
        r.raise_for_status()
        return r

    async def list(self, path: str, **params: Any) -> list[dict]:
        """Follows DRF pagination ({results, next}) or returns a bare list."""
        out: list[dict] = []
        url: str | None = path
        while url:
            r = await self.c.get(url, params=params if url == path else None)
            r.raise_for_status()
            d = r.json()
            if isinstance(d, list):
                return d
            out.extend(d.get("results") or [])
            url = d.get("next")
        return out

    # convenience
    async def organisations(self) -> list[dict]:
        return await self.list("/organisations/")

    async def projects(self, org_id: int) -> list[dict]:
        return await self.list(f"/organisations/{org_id}/projects/")

    async def environments(self, project_id: int) -> list[dict]:
        return await self.list("/environments/", project=project_id)

    async def features(self, project_id: int) -> list[dict]:
        return await self.list(f"/projects/{project_id}/features/")

    async def mv_options(self, project_id: int, feature_id: int) -> list[dict]:
        return await self.list(f"/projects/{project_id}/features/{feature_id}/mv-options/")

    async def segments(self, project_id: int) -> list[dict]:
        return await self.list(f"/projects/{project_id}/segments/")

    async def experiments(self, env_key: str) -> list[dict]:
        return await self.list(f"/environments/{env_key}/experiments/")

    async def metrics(self, env_key: str) -> list[dict]:
        return await self.list(f"/environments/{env_key}/experiment-metrics/")
