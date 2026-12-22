**Send the change only.** A module that sends values to the site computes them
for its records, keeps only those the site has not accepted yet
(`magento.backend._magento_values_to_send`), sends them, then records each
answer (`_magento_record_accepted`, or `_magento_record_refused` after the
rollback of the savepoint of the failed call). A value refused for its data is
not sent again until it changes. *Resend everything to the site* makes the next
pass of each flow send every value again.

**Alerts.** `_magento_alert` tells the Magento managers what a pass met, in a
transaction of its own.
