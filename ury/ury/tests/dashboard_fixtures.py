"""Branch configuration for dashboard unit tests that mock the reporting database."""
from unittest.mock import patch

import frappe


def mock_branch_companies(case, owners):
    get_all = frappe.db.get_all

    def rows(doctype, *args, **kwargs):
        if doctype != "Branch":
            return get_all(doctype, *args, **kwargs)
        names = kwargs.get("filters", {}).get("name")
        if isinstance(names, (list, tuple)):
            names = names[1]
        elif isinstance(names, str):
            names = [names]
        return [frappe._dict(name=name, company=company) for name, company in owners.items()
                if names is None or name in names]

    case.enterContext(patch.object(frappe.db, "get_all", side_effect=rows))
