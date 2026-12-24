# Copyright 2026 Acsone
# Author: Pierre Verkest <pierre.verkest@apycod.fr>
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import json

from lxml import etree

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tools import SQL
from odoo.tools.safe_eval import safe_eval

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged("-at_install", "post_install")
class TestAccountSingleCompany(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company_data_b = cls.setup_other_company(name="Code company B")
        cls.company_a = cls.company_data["company"]
        cls.company_b = company_data_b["company"]
        cls.company_c = cls.env["res.company"].create({"name": "Code company C"})
        cls.reader = cls._make_reader(
            "single_code_reader_abc", cls.company_a | cls.company_b | cls.company_c
        )
        cls.restricted_reader = cls._make_reader(
            "single_code_reader_bc", cls.company_b | cls.company_c
        )
        cls.account_a = cls._make_account(cls.company_a, "TEST140", "Code account A")
        cls.account_b = cls._make_account(cls.company_b, "TEST140", "Code account B")
        cls.account_lower = cls._make_account(cls.company_a, "TEST130", "Code lower")
        cls.item_a = cls._make_item(cls.company_data, cls.account_a)
        cls.item_b = cls._make_item(company_data_b, cls.account_b)
        cls.item_lower = cls._make_item(cls.company_data, cls.account_lower)

    @classmethod
    def _make_reader(cls, login, companies, groups="account.group_account_readonly"):
        return new_test_user(
            cls.env,
            login=login,
            groups=f"{groups},base.group_multi_company,base.group_allow_export",
            company_id=companies[0].id,
            company_ids=[Command.set(companies.ids)],
        )

    @classmethod
    def _make_account(cls, company, code, name):
        return (
            cls.env["account.account"]
            .with_company(company)
            .create(
                {
                    "name": name,
                    "code": code,
                    "account_type": "asset_current",
                    "company_ids": [Command.set(company.ids)],
                }
            )
        )

    @classmethod
    def _make_item(cls, company_data, account):
        move = (
            cls.env["account.move"]
            .with_company(company_data["company"])
            .create(
                {
                    "date": "2026-01-15",
                    "journal_id": company_data["default_journal_misc"].id,
                    "line_ids": [
                        Command.create(
                            {
                                "name": "Code debit",
                                "account_id": account.id,
                                "debit": 10,
                            }
                        ),
                        Command.create(
                            {
                                "name": "Code credit",
                                "account_id": company_data[
                                    "default_account_revenue"
                                ].id,
                                "credit": 10,
                            }
                        ),
                    ],
                }
            )
        )
        return move.line_ids.filtered(lambda line: line.account_id == account)

    def _as_reader(self, record, companies, user=None):
        return record.with_user(user or self.reader).with_context(
            allowed_company_ids=companies.ids
        )

    def _account_scope(self):
        return [
            ("id", "in", (self.account_a | self.account_b | self.account_lower).ids)
        ]

    def _item_scope(self):
        return [("id", "in", (self.item_a | self.item_b | self.item_lower).ids)]

    def test_code_and_label_when_other_company_current(self):
        """Same code and label, native storage in the company of the account."""
        for companies in (self.company_a, self.company_b | self.company_a):
            with self.subTest(companies=companies.ids):
                account = self._as_reader(self.account_a, companies)
                self.assertEqual(account.code, "TEST140")
                self.assertEqual(account.placeholder_code, "TEST140")
                self.assertEqual(account.display_name, "TEST140 Code account A")
                self.assertEqual(
                    account.single_company_code_other_root, len(companies) > 1
                )
        account = self._as_reader(self.account_a, self.company_b | self.company_a)
        self.assertFalse(account.code_store)

    def test_code_sql_is_not_evaluated_per_row(self):
        """The kernel reads the code of every ancestor of every account, once per
        candidate account in some query plans. The subquery of the module must not
        depend on the row, so that the database reads it once."""
        accounts = self._as_reader(
            self.env["account.account"], self.company_b | self.company_a
        )
        query = accounts._search([("code", "=like", "TEST%")], order="code_path, id")
        self.env.flush_all()
        self.env.cr.execute(SQL("EXPLAIN (FORMAT JSON) %s", query.select()))
        plans = [self.env.cr.fetchone()[0][0]["Plan"]]
        subplans = []
        while plans:
            node = plans.pop()
            plans.extend(node.get("Plans", ()))
            if node.get("Parent Relationship") == "SubPlan":
                text = json.dumps(node)
                if "single_code_company" in text:
                    subplans.append(text)
        self.assertTrue(subplans)
        for text in subplans:
            self.assertNotRegex(text, r"\b(ancestor|account_account)\.id\b")

    def test_search_and_sort_use_effective_code(self):
        """Exact, prefix, negative and native default hierarchy order."""
        companies = self.company_b | self.company_a
        accounts = self._as_reader(self.env["account.account"], companies)
        scope = self._account_scope()
        equal_codes = {self.account_a.id, self.account_b.id}
        for field, operator, value in (
            ("code", "=", "TEST140"),
            ("code", "in", ["TEST140"]),
            ("code", "=like", "TEST14%"),
            ("placeholder_code", "=ilike", "test140"),
            ("placeholder_code", "in", ["TEST140"]),
            ("display_name", "ilike", "TEST140"),
        ):
            with self.subTest(field=field, operator=operator):
                self.assertEqual(
                    set(accounts.search([*scope, (field, operator, value)]).ids),
                    equal_codes,
                )
        self.assertEqual(
            accounts.search([*scope, ("code", "!=", "TEST140")]).ids,
            self.account_lower.ids,
        )
        self.assertFalse(accounts.search([*scope, ("code", "=", False)]))
        self.assertIs(
            accounts._search_placeholder_code("like", "TEST140"), NotImplemented
        )
        for order in ("code asc, id", accounts._order):
            with self.subTest(order=order):
                result = accounts.search(scope, order=order)
                self.assertEqual(result[0].id, self.account_lower.id)
                self.assertEqual(set(result[1:].ids), equal_codes)

    def test_line_read_sort_group_and_pivot(self):
        """Exercise the list and pivot methods with read-only accounting."""
        companies = self.company_b | self.company_a
        lines = self._as_reader(self.env["account.move.line"], companies)
        scope = self._item_scope()
        self.assertEqual(
            lines.search(scope, order="account_id")[0].id, self.item_lower.id
        )
        self.assertEqual(
            set(lines.search([*scope, ("account_id", "ilike", "TEST140")]).ids),
            {self.item_a.id, self.item_b.id},
        )
        result = lines.browse(self.item_a.id).web_read(
            {"account_id": {"fields": {"display_name": {}}}}
        )
        self.assertEqual(
            result[0]["account_id"]["display_name"], "TEST140 Code account A"
        )

        groups = lines.formatted_read_group(
            scope, ["account_id"], ["debit:sum"], order="account_id"
        )
        self.assertEqual(groups[0]["account_id"][0], self.account_lower.id)
        pivot, subtotals, total = lines.formatted_read_grouping_sets(
            scope, [["account_id"], ["company_id"], []], ["debit:sum"]
        )
        expected = {
            self.account_a.id: ("TEST140 Code account A", 10),
            self.account_b.id: ("TEST140 Code account B", 10),
            self.account_lower.id: ("TEST130 Code lower", 10),
        }
        for rows in (groups, pivot):
            found = {
                row["account_id"][0]: (row["account_id"][1], row["debit:sum"])
                for row in rows
            }
            self.assertEqual(found, expected)
        self.assertEqual(total[0]["debit:sum"], 30)
        self.assertEqual(
            {row["company_id"][0]: row["debit:sum"] for row in subtotals},
            {self.company_a.id: 20, self.company_b.id: 10},
        )
        for row in pivot:
            detail = lines.search([*scope, *row["__extra_domain"]])
            self.assertEqual(len(detail), 1)
            self.assertEqual(detail.account_id.id, row["account_id"][0])
            self.assertEqual(detail.debit, row["debit:sum"])

    def test_selected_companies_and_unauthorized_company(self):
        """Record visibility follows existing rules, including a sudo label."""
        accounts = self.env["account.account"]
        lines = self.env["account.move.line"]
        for companies, expected_accounts, expected_items in (
            (
                self.company_a,
                self.account_a | self.account_lower,
                self.item_a | self.item_lower,
            ),
            (
                self.company_b,
                self.account_b,
                self.item_b,
            ),
            (self.company_c, accounts, lines),
        ):
            with self.subTest(companies=companies.ids):
                account_ids = (
                    self._as_reader(accounts, companies)
                    .search(self._account_scope())
                    .ids
                )
                item_ids = (
                    self._as_reader(lines, companies).search(self._item_scope()).ids
                )
                self.assertEqual(set(account_ids), set(expected_accounts.ids))
                self.assertEqual(set(item_ids), set(expected_items.ids))

        restricted = self._as_reader(
            self.account_a, self.company_b, self.restricted_reader
        )
        allowed = self._as_reader(self.account_a, self.company_b | self.company_a)
        self.assertEqual(allowed.sudo().code, "TEST140")
        with self.assertRaises(AccessError):
            restricted.read(["code"])
        with self.assertRaises(AccessError):
            restricted.with_context(allowed_company_ids=self.company_a.ids).search(
                [("id", "=", self.account_a.id)]
            )
        restricted_lines = self._as_reader(
            lines, self.company_b, self.restricted_reader
        )
        self.assertFalse(
            restricted_lines.search(
                [*self._item_scope(), ("account_id", "ilike", "TEST130")]
            )
        )
        self.assertFalse(restricted.sudo().code)
        self.assertFalse(restricted.sudo().placeholder_code)
        self.assertEqual(restricted.sudo().display_name, "Code account A")
        self.assertFalse(
            restricted.sudo().search(
                [("id", "=", self.account_a.id), ("code", "=", "TEST140")]
            )
        )
        self.assertFalse(
            restricted.sudo().search(
                [
                    ("id", "=", self.account_a.id),
                    ("placeholder_code", "in", ["TEST140"]),
                ]
            )
        )
        with self.assertRaises(AccessError):
            allowed.read(["code_store_single_company"])
        for scope in (
            self._item_scope(),
            [*self._item_scope(), ("account_id", "!=", self.account_lower.id)],
        ):
            aggregate = restricted_lines.formatted_read_group(
                scope, ["account_id"], ["debit:sum"]
            )
            self.assertEqual(
                [(row["account_id"][0], row["debit:sum"]) for row in aggregate],
                [(self.account_b.id, 10)],
            )
        self.assertEqual(
            restricted_lines.search(self._item_scope()).export_data(
                ["account_id/code"]
            )["datas"],
            [["TEST140"]],
        )
        with self.assertRaises(AccessError):
            restricted.export_data(["code"])

    def test_internal_column_cannot_filter_sort_group_or_export(self):
        """The internal column is refused to every non superuser, not only on read."""
        accounts = self._as_reader(
            self.env["account.account"], self.company_b | self.company_a
        )
        field = "code_store_single_company"
        for label, call in (
            ("filter", lambda: accounts.search([(field, "=", "TEST140")])),
            ("sort", lambda: accounts.search(self._account_scope(), order=field)),
            (
                "group",
                lambda: accounts.formatted_read_group(
                    self._account_scope(), [field], ["__count"]
                ),
            ),
            (
                "export",
                lambda: accounts.search(self._account_scope()).export_data([field]),
            ),
        ):
            with self.subTest(label), self.assertRaises(AccessError):
                call()

    def test_native_code_context_gives_nothing_more_to_a_restricted_user(self):
        """The context key only removes the fallback: it opens no record and no code."""
        for value in (True, False):
            with self.subTest(value=value):
                restricted = self._as_reader(
                    self.account_a, self.company_b, self.restricted_reader
                ).with_context(_single_company_code_native=value)
                with self.assertRaises(AccessError):
                    restricted.read(["code"])
                self.assertFalse(restricted.sudo().code)
                domain = [("id", "=", self.account_a.id), ("code", "=", "TEST140")]
                self.assertFalse(restricted.sudo().search(domain))
                self.assertEqual(
                    self._as_reader(
                        self.env["account.account"],
                        self.company_b,
                        self.restricted_reader,
                    )
                    .with_context(_single_company_code_native=value)
                    .search(self._account_scope()),
                    self.account_b,
                )

    def test_code_update_then_shared_and_single_again(self):
        """Recompute after renaming, sharing, and returning to one company."""
        account = self.account_a.with_company(self.company_a)
        reader_a = self._as_reader(account, self.company_a | self.company_b)
        reader_b = self._as_reader(account, self.company_b | self.company_a)
        self.assertEqual(reader_b.code, "TEST140")
        account.code = "TEST141"
        self.assertEqual(reader_b.code, "TEST141")
        self.assertIn(
            reader_b,
            reader_b.search([("id", "=", account.id), ("code", "=", "TEST141")]),
        )
        account.write({"company_ids": [Command.link(self.company_b.id)]})
        account.with_company(self.company_b).code = "TEST142"
        self.assertFalse(account.sudo().code_store_single_company)
        self.assertEqual((reader_a.code, reader_b.code), ("TEST141", "TEST142"))
        reader_c = self._as_reader(account, self.company_c | self.company_a)
        self.assertFalse(reader_c.code)
        self.assertFalse(
            reader_c.search([("id", "=", account.id), ("code", "=", "TEST141")])
        )

        account.write({"company_ids": [Command.unlink(self.company_b.id)]})
        self.assertEqual(reader_b.code, "TEST141")
        self.assertEqual(reader_b.placeholder_code, "TEST141")
        self.assertEqual(reader_b.code_store, "TEST142")
        self.assertFalse(
            reader_b.search([("id", "=", account.id), ("code", "=", "TEST142")])
        )

    def test_consolidation_mapping_reads_native_company_code(self):
        """The mapping editor keeps empty native entries for other companies."""
        account = self._as_reader(self.account_a, self.company_b | self.company_a)
        self.assertEqual(account.code, "TEST140")
        mappings = account.sudo().code_mapping_ids
        self.assertEqual(
            mappings.filtered(lambda row: row.company_id == self.company_a).code,
            "TEST140",
        )
        other = mappings.filtered(lambda row: row.company_id == self.company_b)
        self.assertEqual(len(other), 1)
        self.assertFalse(other.code)

    def test_empty_code_uses_native_residual_for_read_search_and_order(self):
        """An explicit empty code is absent for the fallback."""
        self.account_a.with_company(self.company_a).code = ""
        self.account_a.with_company(self.company_b).code = "TEST120"
        account = self._as_reader(self.account_a, self.company_b | self.company_a)
        self.assertEqual(account.with_company(self.company_a).code_store, "")
        self.assertEqual(account.code, "TEST120")
        self.assertEqual(account.placeholder_code, "TEST120")
        scope = self._account_scope()
        for domain in (
            [("code", "=", "TEST120")],
            [("placeholder_code", "in", ["TEST120"])],
        ):
            self.assertEqual(account.search([*scope, *domain]), account)
        self.assertNotIn(account, account.search([*scope, ("code", "!=", "TEST120")]))
        self.assertEqual(account.search(scope, order="code, id")[:1], account)
        self.assertEqual(
            account.search(scope, order="placeholder_code, id")[:1], account
        )

    def test_hierarchy_and_branch_membership(self):
        """Full account path, and access to a branch distinct from its root."""
        branch = self.env["res.company"].create(
            {"name": "Code branch A", "parent_id": self.company_a.id}
        )
        branch_only = self._make_reader("code_only_branch", self.company_b | branch)
        root_only = self._make_reader("code_only_root", self.company_b | self.company_a)
        account = self._make_account(branch, "TEST199", "Branch code")
        self.assertEqual(account.with_company(self.company_a).code_store, "TEST199")
        scoped = self._as_reader(account, self.company_b | branch, branch_only)
        self.assertEqual(scoped.code, "TEST199")
        domain = [("id", "=", account.id), ("code", "=", "TEST199")]
        self.assertEqual(scoped.search(domain), scoped)
        excluded = self._as_reader(account, self.company_b, root_only).sudo()
        self.assertFalse(excluded.code)
        self.assertFalse(excluded.search(domain))
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.account_a.with_company(self.company_a).code = "TEST199"

        child = self._make_account(self.company_a, "TEST151", "Code child")
        grandchild = self._make_account(self.company_a, "TEST112", "Code grandchild")
        child.parent_id = self.account_a
        grandchild.parent_id = child
        parent = self._as_reader(self.account_a, self.company_b | self.company_a)
        branch_ids = (self.account_a | child | grandchild).ids
        order = parent.search([("id", "in", branch_ids)], order="code_path, id")
        self.assertEqual(order.ids, branch_ids)
        self.assertEqual(order[-1].code_path, "TEST140 / TEST151 / TEST112")

    def test_archive_does_not_make_a_shared_account_single(self):
        """Archive changes membership, never the number of linked companies."""
        reader = self._make_reader(
            "code_archive_reader", self.company_b | self.company_a | self.company_c
        )
        account_c = self._make_account(self.company_c, "TEST160", "Code archived")
        self.account_a.write({"company_ids": [Command.link(self.company_c.id)]})
        shared = self._as_reader(self.account_a, self.company_b, reader).sudo()
        archive = self._as_reader(account_c, self.company_b, reader).sudo()
        domain = [("id", "=", archive.id), ("code", "=", "TEST160")]
        for active in (True, False, True):
            with self.subTest(active=active):
                self.company_c.active = active
                self.assertEqual(archive.code or False, "TEST160" if active else False)
                self.assertEqual(bool(archive.search(domain)), active)
                self.assertFalse(shared.code)
                self.assertFalse(shared.code_store_single_company)

    def test_internal_reader_code_and_display_name(self):
        """An internal user gets the code under the native read rule."""
        companies = self.company_b | self.company_a
        internal = self._make_reader("code_internal", companies, "base.group_user")
        self.assertFalse(internal.has_group("account.group_account_readonly"))
        record = self._as_reader(self.account_a, companies, internal)
        self.assertEqual(record.read(["code", "display_name"])[0]["code"], "TEST140")
        self.assertEqual(record.display_name, "Code account A")
        self.assertEqual(record.export_data(["code"])["datas"], [["TEST140"]])

    def test_direct_write_and_import_validate_active_native_value(self):
        """Validate the written value even when another code is displayed."""
        companies = self.company_b | self.company_a
        manager = self._make_reader(
            "code_write_manager", companies, "account.group_account_manager"
        )
        account = self._as_reader(self.account_a, companies, manager)
        self.assertEqual(account.code, "TEST140")
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            account.write({"code": "invalid/code"})
        self.assertFalse(account.code_store)
        account.write({"code": "TEST124"})
        self.assertEqual(account.code_store, "TEST124")
        self.assertEqual(account.code, "TEST140")
        result = account.load([".id", "code"], [[str(account.id), "TEST125"]])
        self.assertEqual(result["ids"], account.ids, result["messages"])
        self.assertEqual(account.code_store, "TEST125")
        result = account.load([".id", "code"], [[str(account.id), "invalid/code"]])
        self.assertTrue(
            any(message["type"] == "error" for message in result["messages"])
        )
        self.assertEqual(account.code_store, "TEST125")

    def test_prefix_copy_and_refusal_to_unlink_company_with_moves(self):
        """Native creation, mapping copy, uniqueness and link protection."""
        model = self.env["account.account"].with_company(self.company_a)
        account = model.create(
            {
                "name": "Prefix code",
                "prefix": "TEST",
                "code_digits": 8,
                "account_type": "asset_current",
            }
        )
        self.assertTrue(account.code.startswith("TEST"))
        account.write({"company_ids": [Command.link(self.company_b.id)]})
        account.with_company(self.company_b).code = "TEST188"
        duplicate = account.copy()
        self.assertEqual(duplicate.company_ids, account.company_ids)
        for company in account.company_ids:
            old = account.with_company(company).code
            new = duplicate.with_company(company).code
            self.assertTrue(new)
            self.assertNotEqual(new, old)
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                duplicate.with_company(company).code = old
        self.account_b.write({"company_ids": [Command.link(self.company_a.id)]})
        with self.assertRaises(UserError), self.env.cr.savepoint():
            self.account_b.write({"company_ids": [Command.unlink(self.company_b.id)]})

    def test_relation_import_uses_native_resolution(self):
        """Duplicate cross-company codes, exact import and external ID."""
        journals = self.env["account.journal"]
        self.env["ir.model.data"].create(
            {
                "module": "__export__",
                "name": "test_b_account",
                "model": "account.account",
                "res_id": self.account_b.id,
            }
        )
        for code, companies, field, value in (
            ("TJ001", self.company_b, "default_account_id", "TEST140"),
            ("TJ002", self.company_b | self.company_a, "default_account_id", "TEST140"),
            (
                "TJ003",
                self.company_b | self.company_a,
                "default_account_id/id",
                "__export__.test_b_account",
            ),
        ):
            with self.subTest(code=code):
                model = journals.with_context(allowed_company_ids=companies.ids)
                result = model.load(
                    ["name", "code", "type", field],
                    [[f"Journal {code}", code, "general", value]],
                )
                self.assertFalse(result["messages"])
                self.assertEqual(
                    model.browse(result["ids"]).default_account_id, self.account_b
                )

        # A true native ambiguity (matching name in A and matching code in B)
        # keeps the native first match and warning, under the same ordered selection.
        self.account_a.name = "TEST140"
        model = journals.with_context(
            allowed_company_ids=(self.company_b | self.company_a).ids,
            _import_current_module="__import__",
        )
        converter = model.env["ir.fields.converter"]
        with self.env.cr.savepoint() as savepoint:
            args = (
                model,
                model._fields["default_account_id"],
                None,
                "TEST140",
                savepoint,
            )
            expected = converter.with_context(
                _single_company_code_native=True
            ).db_id_for(*args)
            actual = converter.db_id_for(*args)
        # (record id, warnings): warnings are compared by their text.
        self.assertEqual(actual[0], expected[0])
        self.assertEqual(len(actual[1]), 1)
        self.assertEqual([str(w) for w in actual[1]], [str(w) for w in expected[1]])

    def test_view_modifiers_for_single_account_code(self):
        """Installed form and list, including the bulk-edit modifier."""
        companies = self.company_b | self.company_a
        manager = self._make_reader(
            "code_view_manager", companies, "account.group_account_manager"
        )
        account = self._as_reader(self.account_a, companies, manager)
        for view_type, expression in (
            ("form", "//h1//field[@name='code']"),
            ("list", "//list/field[@name='code']"),
        ):
            arch = etree.fromstring(account.get_view(view_type=view_type)["arch"])
            (code,) = arch.xpath(expression)
            modifier = code.get("readonly")
            for record, expected in (
                (account, True),
                (account.with_company(self.company_a), False),
            ):
                readonly_outside_root = record.single_company_code_other_root
                self.assertEqual(
                    bool(
                        safe_eval(
                            modifier,
                            {
                                "id": record.id,
                                "single_company_code_other_root": readonly_outside_root,
                            },
                        )
                    ),
                    expected,
                )
