# Copyright 2026 Open-I-Tech
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
# Module of Open-I-Tech, not of the OCA.
# pylint: disable=manifest-required-author
{
    "name": "Magento Base",
    "summary": "Generic link to a Magento 2 site: settings, REST client, "
    "store views, flows and their silence alert, products created on the "
    "site, prices and images read from it, on queue_job",
    "version": "19.0.1.2.0",
    "category": "Connector",
    "author": "Open-I-Tech",
    "website": "https://github.com/OCA/connector-magento",
    "license": "AGPL-3",
    "development_status": "Alpha",
    "external_dependencies": {"python": ["requests"]},
    # No dependency on the OCA "connector" framework nor on connector_magento:
    # one backend, a small REST client and queue_job are enough.
    "depends": ["mail", "product", "queue_job", "server_environment"],
    "data": [
        "security/magento_security.xml",
        "security/ir.model.access.csv",
        "data/ir_cron_data.xml",
        "views/magento_backend_views.xml",
        "views/magento_product_views.xml",
        "views/magento_menus.xml",
        "views/product_views.xml",
    ],
}
