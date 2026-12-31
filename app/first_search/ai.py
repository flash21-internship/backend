"""AI 서버(Qwen)에 질문을 보내 조건을 받는다."""

import os
from datetime import date

import httpx


class AIUnavailable(Exception):
    pass


class RemoteAI:
    def extract(self, content: str, as_of: date) -> dict:
        url = os.getenv("AI_URL", "http://localhost:8001")
        try:
            # AI 서버의 모델 제한(45초)보다 길고 Nginx 기본 제한(60초)보다 짧게 둔다.
            response = httpx.post(
                f"{url}/extract",
                json={"content": content},
                timeout=httpx.Timeout(50, connect=3),
            )
        except httpx.ConnectTimeout:
            raise AIUnavailable from None
        except httpx.TimeoutException:
            raise TimeoutError from None
        except httpx.HTTPError:
            raise AIUnavailable from None
        if response.status_code == 504:
            raise TimeoutError
        if response.status_code == 503:
            raise AIUnavailable
        if not response.is_success:
            raise ValueError("AI response")
        reply = response.json()
        if not isinstance(reply, dict):
            raise ValueError("AI response")
        return {"as_of": as_of, **reply}
