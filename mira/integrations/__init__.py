"""External app integrations (Google Calendar/Gmail, Notion, Discord).

Each client degrades gracefully: if it isn't configured or the network is
down, tools return a friendly "not configured / couldn't reach it" summary
instead of raising, so the agent loop never breaks (same contract as music.py).
"""
