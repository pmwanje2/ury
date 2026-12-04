import importlib
import unittest
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

import frappe

from ury import role_permissions
from ury.patches.v2_0 import default_permissions

LEDGERS = ("Bin", "Stock Ledger Entry", "GL Entry", "Payment Ledger Entry")
MUTATIONS = ("write", "create", "delete", "submit", "cancel", "amend", "import")
PATCH = "ury.patches.v3_48.revoke_immutable_ledger_writes"


class TestImmutableLedgerPermissions(unittest.TestCase):
    def test_seed_grants(self):
        actual = {}
        for role, grants in role_permissions.permissions_map.items():
            for ledger, perms in grants:
                if ledger in LEDGERS:
                    self.assertFalse(any(perms.get(flag) for flag in MUTATIONS), (role, ledger))
                    actual[role, ledger] = {key for key, value in perms.items() if value}

        expected = {}
        for index, role in enumerate(("URY Captain", "URY Cashier", "URY Manager", "URY Admin")):
            for ledger in LEDGERS[:(1, 2, 4, 4)[index]]:
                flags = {"select", "read"}
                if index >= 2 and ledger != "Bin":
                    flags.add("report")
                if role == "URY Admin":
                    flags.add("export")
                    if ledger == "Stock Ledger Entry":
                        flags.add("share")
                expected[role, ledger] = flags
        self.assertEqual(actual, expected)

    def test_legacy_patch_grants(self):
        with patch.object(default_permissions, "apply_permissions") as apply:
            default_permissions.execute()

        seen = set()
        for call in apply.call_args_list:
            ledger, role, perms = call.args
            if ledger in LEDGERS:
                seen.add(ledger)
                with self.subTest(role=role, ledger=ledger):
                    self.assertFalse(any(perms.get(flag) for flag in MUTATIONS), perms)
        self.assertEqual(seen, set(LEDGERS))

    def test_patch_registration(self):
        manifest = (Path(role_permissions.__file__).parent / "patches.txt").read_text().splitlines()
        self.assertEqual(manifest.count(PATCH), 1)
        self.assertGreater(manifest.index(PATCH), manifest.index("[post_model_sync]"))
        self.assertGreater(manifest.index(PATCH), manifest.index("ury.patches.v2_0.default_permissions"))

    def setUp(self):
        self.rows = {}
        self.db = Mock()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(frappe, "db", self.db))
        stack.enter_context(patch.object(frappe, "get_all", self.get_all))
        self.clear = stack.enter_context(patch.object(frappe, "clear_cache"))
        self.db.set_value.side_effect = self.set_value

    def add_row(self, parent, role, level, **flags):
        name = f"perm-{len(self.rows)}"
        self.rows[name] = dict(name=name, parent=parent, role=role, permlevel=level, **flags)
        return name

    def get_all(self, doctype, *, filters, or_filters, fields):
        self.assertEqual(doctype, "Custom DocPerm")
        return [
            frappe._dict({field: row[field] for field in fields})
            for row in self.rows.values()
            if all(op == "in" and row[key] in values for key, (op, values) in filters.items())
            and any(row.get(key) == value for key, value in or_filters.items())
        ]

    def set_value(self, doctype, name, values, **kwargs):
        self.assertEqual(doctype, "Custom DocPerm")
        self.rows[name].update(values)

    def test_migration(self):
        dirty = []
        roles = ("URY Captain", "URY Cashier", "URY Manager", "URY Admin")
        for i, flag in enumerate(MUTATIONS):
            dirty.append(self.add_row(LEDGERS[i % 4], roles[i % 4], i, read=1, select=1, report=1, **{flag: 1}))
        self.add_row("GL Entry", "Accounts Manager", 0, write=1)
        self.add_row("Stock Entry", "URY Manager", 0, create=1)
        self.add_row("Bin", "URY Cashier", 0, read=1)
        expected = deepcopy(self.rows)
        for name in dirty:
            expected[name].update(dict.fromkeys(MUTATIONS, 0))

        execute = importlib.import_module(PATCH).execute
        execute()
        self.assertEqual(self.rows, expected)
        self.assertEqual({call.kwargs["doctype"] for call in self.clear.call_args_list}, set(LEDGERS))
        self.db.set_value.reset_mock()
        self.clear.reset_mock()
        execute()
        self.db.set_value.assert_not_called()
        self.clear.assert_not_called()

    def test_repeated_setup(self):
        name = self.add_row("Bin", "URY Captain", 0, read=1, write=1, create=1)
        with (
            patch.object(role_permissions, "add_permission"),
            patch.object(role_permissions, "validate_permissions_for_doctype"),
            patch.object(role_permissions, "update_permission_property") as update,
        ):
            def apply(doctype, role, permlevel, ptype, value, **kwargs):
                if (doctype, role, permlevel) == ("Bin", "URY Captain", 0):
                    self.rows[name][ptype] = value

            update.side_effect = apply
            role_permissions.setup_role_permissions()
        self.assertEqual((self.rows[name]["write"], self.rows[name]["create"]), (0, 0))
