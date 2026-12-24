# Copyright 2026 Acsone
# Author: Pierre Verkest <pierre.verkest@apycod.fr>
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import api, fields, models
from odoo.tools import SQL

NATIVE_CODE_CONTEXT = "_single_company_code_native"


class AccountAccount(models.Model):
    _inherit = "account.account"

    code_store_single_company = fields.Char(
        string="Single Company Account Code",
        size=64,
        compute="_compute_code_store_single_company",
        store=True,
        compute_sudo=True,
        groups=".",  # Internal storage. Expose the code through the guarded compute.
    )
    single_company_code_other_root = fields.Boolean(
        compute="_compute_single_company_code_other_root",
        compute_sudo=True,
    )
    placeholder_code = fields.Char(depends_context=("uid", NATIVE_CODE_CONTEXT))
    code_path = fields.Char(depends_context=("company", "uid", NATIVE_CODE_CONTEXT))
    root_id = fields.Many2one(depends_context=("uid", NATIVE_CODE_CONTEXT))
    display_name = fields.Char(depends_context=("uid", NATIVE_CODE_CONTEXT))

    @api.depends("company_ids", "company_ids.parent_path", "code_store")
    def _compute_code_store_single_company(self):
        accounts_with_all_companies = self.with_context(active_test=False)
        for companies, accounts in accounts_with_all_companies.grouped(
            "company_ids"
        ).items():
            if len(companies) == 1:
                for account in accounts.with_company(companies.root_id):
                    account.code_store_single_company = account.code_store
            else:
                accounts.code_store_single_company = False

    @api.depends("company_ids", "company_ids.parent_path")
    @api.depends_context("company")
    def _compute_single_company_code_other_root(self):
        active_root = self.env.company.root_id
        for account in self.with_context(active_test=False):
            account.single_company_code_other_root = (
                len(account.company_ids) == 1
                and account.company_ids.root_id != active_root
            )

    def _single_company_code_reader_company_ids(self):
        # Match _get_company_ids without its cross-transaction cache on the user:
        # archiving a company changes membership for the fallback immediately.
        user = self.env.user.with_context(active_test=False)
        return (user.company_id | user.company_ids.filtered("active")).ids

    @api.depends(
        "code_store",
        "code_store_single_company",
        "company_ids.parent_path",
        "company_ids.active",
    )
    @api.depends_context("company", "uid", NATIVE_CODE_CONTEXT)
    def _compute_code(self):
        super()._compute_code()
        if self.env.context.get(NATIVE_CODE_CONTEXT):
            return
        authorized_company_ids = set(self._single_company_code_reader_company_ids())
        active_root = self.env.company.root_id
        for account in self:
            companies = account.sudo().with_context(active_test=False).company_ids
            if (
                len(companies) == 1
                and companies.id in authorized_company_ids
                and companies.root_id != active_root
                and (single_code := account.sudo().code_store_single_company)
            ):
                account.code = single_code

    def _single_company_code_to_sql(self, table):
        # The SQL compute may run in sudo. Use the user's memberships, as in Python.
        # The subquery must not depend on the row: the kernel may evaluate this
        # expression for every ancestor of every account, once per candidate
        # account. An uncorrelated subquery is read once and hashed.
        return SQL(
            """
            CASE WHEN NULLIF(%(code)s, '') IS NOT NULL AND %(account_id)s IN (
                SELECT single_code_company.account_account_id
                  FROM account_account_res_company_rel AS single_code_company
                  JOIN res_company AS code_company
                    ON code_company.id = single_code_company.res_company_id
                 GROUP BY single_code_company.account_account_id
                HAVING COUNT(*) = 1
                   AND BOOL_AND(
                       single_code_company.res_company_id
                       IN %(authorized_company_ids)s
                       AND split_part(%(company_path)s, '/', 1) <> %(root_id)s
                   )
            ) THEN NULLIF(%(code)s, '') END
            """,
            code=table.code_store_single_company,
            account_id=table.id,
            authorized_company_ids=tuple(
                self._single_company_code_reader_company_ids()
            ),
            root_id=str(self.env.company.root_id.id),
            company_path=SQL.identifier(
                "code_company",
                "parent_path",
                self.env["res.company"]._fields["parent_path"],
            ),
            to_flush=self._fields["company_ids"],
        )

    def _compute_sql_code(self, table):
        native_code = super()._compute_sql_code(table)
        if self.env.context.get(NATIVE_CODE_CONTEXT):
            return native_code
        return SQL(
            "COALESCE(%s, %s)", self._single_company_code_to_sql(table), native_code
        )

    def _compute_sql_placeholder_code(self, table):
        native_code = super()._compute_sql_placeholder_code(table)
        if self.env.context.get(NATIVE_CODE_CONTEXT):
            return native_code
        return SQL(
            "COALESCE(%s, %s)", self._single_company_code_to_sql(table), native_code
        )

    @api.model_create_multi
    def create(self, vals_list):
        # Odoo selects the creation company, including for prefix-generated codes.
        accounts = self.with_context(**{NATIVE_CODE_CONTEXT: True})
        return super(AccountAccount, accounts).create(vals_list).with_env(self.env)

    def write(self, vals):
        if "code" not in vals:
            return super().write(vals)
        # Keep the inverse, its immediate recompute and constraints in one cache.
        accounts = self.with_context(**{NATIVE_CODE_CONTEXT: True})
        return super(AccountAccount, accounts).write(vals)

    def copy_data(self, default=None):
        accounts = self.with_context(**{NATIVE_CODE_CONTEXT: True})
        return super(AccountAccount, accounts).copy_data(default)

    @api.model
    @api.readonly
    def name_search(self, name="", domain=None, operator="ilike", limit=100):
        accounts = self
        if "_import_current_module" in self.env.context:
            # BaseModel.load sets this for relational conversion, including API imports.
            accounts = self.with_context(**{NATIVE_CODE_CONTEXT: True})
        return super(AccountAccount, accounts).name_search(
            name, domain, operator, limit
        )
