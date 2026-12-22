"""R-G8: a copy of the database calls no Magento site."""

from odoo.modules.neutralize import get_neutralization_queries
from odoo.tests import tagged

from .common import MagentoCase


@tagged("post_install", "-at_install")
class TestNeutralize(MagentoCase):
    def test_neutralize(self):
        cron = self.env.ref("magento_base.ir_cron_magento_silence")
        cron.active = True
        flow = self.backend._magento_flow("orders", "Order import")
        self.env["magento.flow.alert"].create(
            {"flow_id": flow.id, "alerted_at": "2027-01-11 10:00:00"}
        )
        queries = list(get_neutralization_queries(["magento_base"]))
        self.assertTrue(queries, "magento_base must ship data/neutralize.sql")
        self.env.flush_all()
        for query in queries:
            self.env.cr.execute(query)
        self.env.invalidate_all()
        self.assertFalse(self.backend.location)
        self.assertFalse(cron.active)
        self.assertFalse(flow.silence_alert_at)
