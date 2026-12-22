-- A copy of the database (tests, training) calls no Magento site: the address
-- of every site is emptied, the silence check is stopped and its alerts are
-- forgotten. The token is not in the database: the configuration of the
-- server of the copy has its own, or none.
UPDATE magento_backend
   SET location = NULL;

DELETE FROM magento_flow_alert;

UPDATE ir_cron
   SET active = FALSE
 WHERE id IN (
        SELECT res_id
          FROM ir_model_data
         WHERE module = 'magento_base'
           AND model = 'ir.cron'
       );
