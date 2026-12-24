# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import models


class AccountCodeMapping(models.Model):
    _inherit = "account.code.mapping"

    def _compute_code(self):
        # The consolidation editor must show the value stored for each company.
        mappings = self.with_context(_single_company_code_native=True)
        return super(AccountCodeMapping, mappings)._compute_code()

    def _inverse_code(self):
        mappings = self.with_context(_single_company_code_native=True)
        return super(AccountCodeMapping, mappings)._inverse_code()
