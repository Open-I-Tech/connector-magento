1. Create the site in *Magento > Configuration > Magento sites*, with its
   address and a technical name (for instance `main`).
2. Put the token of the integration in the configuration of the server, never
   in the database:

   ```ini
   [magento_backend.main]
   token = <token of the Magento integration>
   ```
3. *Test the connection to the site*, then *Read the store views of the site*.

A neutralized copy of the database calls no site: its address is emptied and
any call is refused while `database.is_neutralized` is set.

4. *Read the products of the site* lists the products that carry a stock and
   links each one to the article of Odoo of exactly the same reference. It runs
   every night as well.
5. Give each store view the pricelist that receives its prices (*Store
   views* tab), and the time zone of the site (dates of the promotions).
6. *Attribute set of the created products*: the attribute set given by the
   Magento team to the products created by *Create on Magento*.
