"""In-memory IP rate limiter for public endpoints."""

from collections import defaultdict, deque
from time import monotonic

from fastapi import HTTPException, Request, status


class RateLimiter:
    """Sliding-window limiter. Raises 429 when the IP exceeds max_requests."""

    def __init__(self, max_requests: int, window_seconds: int):
        """Keep hit times per IP for window_seconds."""
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def __call__(self, request: Request) -> None:
        """FastAPI dependency. One call counts as one hit for this IP."""
        ip = request.client.host if request.client else "unknown"
        now = monotonic()
        window = self._hits[ip]
        cutoff = now - self.window_seconds
        while window and window[0] < cutoff:
            window.popleft()
        if len(window) >= self.max_requests:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests",
            )
        window.append(now)
