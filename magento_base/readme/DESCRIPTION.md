Generic link between Odoo and a Magento 2 site, without the OCA `connector`
framework: settings of the site, a REST client that sorts the errors of
Magento (data, passing, access), the store views, and the flows with the date
of their last successful pass and an alert when one stays silent. It also
creates a disabled product on the site from an article, and reads the prices,
the promotions and the main image of the products of the site, reads its
orders (one by its number or its internal number, or a page of those that
meet some conditions) and the account of a customer, and invoices a paid
order without mail.

The business rules (which orders are imported, what is sent) live in a module
of the integrator that depends on this one.
