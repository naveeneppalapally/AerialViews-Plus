"""AerialViews+ Phase 2 YouTube health monitoring and catalog validation package."""

# Shared by the trusted phone bootstrap and the monitor in a verified slot.
RATE_LIMIT_CATEGORIES = frozenset({"HTTP_403", "HTTP_429", "BOT_CHALLENGE", "RATE_LIMITED"})
RATE_LIMIT_INCIDENT = "YOUTUBE_BOT_OR_RATE_LIMIT"
