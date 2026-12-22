Generic link between Odoo and a Magento 2 site, without the OCA `connector`
framework: settings of the site, a REST client that sorts the errors of
Magento (data, passing, access), the store views, and the flows with the date
of their last successful pass and an alert when one stays silent.

The business rules (which orders are imported, what is sent) live in a module
of the integrator that depends on this one.
