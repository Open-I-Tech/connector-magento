**Send the change only.** A module that sends values to the site computes them
for its records, keeps only those the site has not accepted yet
(`magento.backend._magento_values_to_send`), sends them, then records each
answer (`_magento_record_accepted`, or `_magento_record_refused` after the
rollback of the savepoint of the failed call). A value refused for its data is
not sent again until it changes. *Resend everything to the site* makes the next
pass of each flow send every value again.

**Alerts.** `_magento_alert` tells the Magento managers what a pass met, in a
transaction of its own.

**Create on Magento.** The button of the article (group *Products / Create*)
plans one task per site. The task reads the reference on the site: if it
exists, the article is only linked to it, nothing is written; otherwise the
product is created **disabled**, with a `url_key` made of the name and the
reference, a price of 0 (the site asks one) and the attributes a module adds
(`_magento_product_create_attributes`). The outcome is written on the article.

**Prices.** `_magento_update_prices` reads the prices and the promotions of a
lot of products in two calls (`base-prices-information`,
`special-price-information`) and keeps them as rules of the pricelist of each
store view: a fixed price per article, a dated rule per promotion (whole days
in the time zone of the site), and a last rule « every article: 0 », so that
an article that the website of the view does not sell comes at 0, to enter.
Only the rules of the connector are written. *Read the prices* runs it for
every product; a module may plan it as tasks.

**Images.** The reading of the products of the site keeps the file of the
main image of each product; a task downloads the images whose file changed
and puts them on the article. An image is never sent back, the description
of the site is never read.
