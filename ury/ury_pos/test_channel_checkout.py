"""Exercise the POS sync entry point with the site-less ordering fixture."""

from unittest import TestCase
from unittest.mock import patch

from ury.ury.api.test_ury_kot_notes import OrderingCases, Row


class TestChannelCheckout(OrderingCases, TestCase):
    def test_delivery_prices_the_saved_invoice_and_its_lines(self):
        self.pos_profile.custom_order_type_price_lists = '{"Delivery":"Delivery Retail"}'
        self.invoice.order_type = "Delivery"

        def get_value(doctype, filters, field, **kwargs):
            if doctype == "Price List" and filters == "Delivery Retail":
                return Row(name=filters, enabled=1, selling=1, custom_company="Company")
            return self.get_value(doctype, filters, field, **kwargs)

        self.framework.db.get_value.side_effect = get_value
        with patch.object(self.order, "price_valid_on", return_value=Row(price_list_rate=125)) as quote:
            self.order.sync_order(
                items=[{"item": "Fish", "item_name": "Fish", "qty": 1}],
                cashier=None, owner=None, mode_of_payment="Cash", customer="Walk-in",
                no_of_pax=1, last_invoice=None, waiter="waiter@example.com",
                pos_profile="POS A", order_type="Delivery",
            )
        self.assertEqual(self.invoice.selling_price_list, "Delivery Retail")
        self.assertEqual(self.invoice.flags.ury_authoritative_price_list, "Delivery Retail")
        self.assertEqual(quote.call_args.args[1], "Delivery Retail")
        self.assertEqual(self.invoice.items[0].rate, 125)
