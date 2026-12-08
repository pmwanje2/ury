"""Compatibility paths for the Manager Portal dashboard RPCs."""

from ury.ury.api.dashboard import (
    get_dashboard_charts,
    get_dashboard_summary,
    get_module_records,
    get_recent_transactions,
)

__all__ = ["get_dashboard_charts", "get_dashboard_summary", "get_module_records", "get_recent_transactions"]
