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
