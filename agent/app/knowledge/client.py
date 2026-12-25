"""助手只读检索客户端。不转发商城凭据，不在知识服务故障时偷偷读取本地知识库。"""
import asyncio

import httpx

from app.knowledge.contract import PublicRule, SEARCH_PATH, SearchRequest, SearchResult
from app.infrastructure import observability as obs
from app.infrastructure.service_urls import KNOWLEDGE_URL


class KnowledgeUnavailable(Exception):
    pass


async def search(request: SearchRequest, *, transport=None) -> SearchResult:
    try:
        async with asyncio.timeout(5), httpx.AsyncClient(base_url=KNOWLEDGE_URL, trust_env=False,
                                                        transport=transport, timeout=httpx.Timeout(4, connect=1)) as client:
            response = await client.post(SEARCH_PATH, json=request.model_dump(), headers=obs.headers())
            if response.status_code == 409:
                raise KnowledgeUnavailable("revision_changed")
            response.raise_for_status()
            return SearchResult.model_validate_json(response.content).check(request)
    except (httpx.TimeoutException, TimeoutError):
        raise KnowledgeUnavailable("timeout") from None
    except httpx.HTTPError:
        raise KnowledgeUnavailable("unavailable") from None
    except ValueError:
        raise KnowledgeUnavailable("invalid_response") from None


async def support(query, *, transport=None):
    """已发布的商城问答和政策，不传用户凭据。"""
    async with httpx.AsyncClient(base_url=KNOWLEDGE_URL, trust_env=False, transport=transport, timeout=4) as http:
        try:
            response = await http.post("/internal/v1/support/search",json={"query":query},headers=obs.headers())
            response.raise_for_status()
            rows = response.json()
            if not isinstance(rows,list) or len(rows)>3:
                raise ValueError
            return [PublicRule.model_validate(r) for r in rows]
        except (httpx.HTTPError, ValueError):
            raise KnowledgeUnavailable("support_unavailable") from None
