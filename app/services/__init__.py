"""Application services — glue between HTTP and the agent/database."""

from app.services.ticket_processing import process_ticket_text

__all__ = ["process_ticket_text"]
