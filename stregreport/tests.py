import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from stregreport.forms import SalesReportForm
from stregreport.models import BreadRazzia
from freezegun import freeze_time

from stregsystem.models import Category, Member, NamedProduct, Order, Product, Room, Sale


class CategoryRankReportTests(TestCase):
    fixtures = ["initial_data"]

    def setUp(self):
        Category.objects.all().delete()

    def test_no_categories(self):
        self.client.login(username="tester", password="treotreo")
        response = self.client.get(reverse("report_categoryranks"), {}, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed("admin/stregsystem/report/ranks.html")

        self.assertEqual(len(response.context['stat_lists']), 0)

    def test_single_category_shown(self):
        self.client.login(username="tester", password="treotreo")
        catA = Category.objects.create(name="Category A")
        catA.save()

        response = self.client.get(reverse("report_categoryranks"), {}, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed("admin/stregsystem/report/ranks.html")

        stat_lists = response.context['stat_lists']

        self.assertEqual(stat_lists[0][0], catA.name)


class SalesReportTests(TestCase):
    fixtures = ["initial_data"]

    def test_sales_view_no_args(self):
        response = self.client.get(reverse("salesreporting", args=0), {}, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed("admin/stregsystem/report/sales.html")

    def test_sales_view_defaults_to_this_month_in_dd_mm_yyyy(self):
        self.client.login(username="tester", password="treotreo")
        with freeze_time("2024-03-15T12:00:00Z"):
            response = self.client.get(reverse("salesreporting"))

        self.assertContains(response, 'value="01-03-2024"')
        self.assertContains(response, 'value="15-03-2024"')

    def test_sales_report_all_ok(self):
        self.client.login(username="tester", password="treotreo")
        response = self.client.post(
            reverse("salesreporting"),
            {"products": ["1"], "from_date": "01-07-2007", "to_date": "30-07-2007"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed("admin/stregsystem/report/sales.html")
        self.assertSequenceEqual(response.context["sales"], [('', 'TOTAL', 0, 0, '0.00')])

    def test_sales_report_accepts_iso_dates(self):
        self.client.login(username="tester", password="treotreo")
        response = self.client.post(
            reverse("salesreporting"),
            {"products": ["1"], "from_date": "2007-07-01", "to_date": "2007-07-30"},
        )

        self.assertEqual(response.context["from_date"], datetime.date(2007, 7, 1))
        self.assertEqual(response.context["to_date"], datetime.date(2007, 7, 30))

    def test_sales_report_invalid_products(self):
        self.client.login(username="tester", password="treotreo")
        response = self.client.post(
            reverse("salesreporting"),
            {"products": ["abe"], "from_date": "01-07-2007", "to_date": "30-07-2007"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed("admin/stregsystem/report/sales.html")
        self.assertIn("products", response.context["form"].errors)
        self.assertNotIn("sales", response.context)

    def test_sales_report_invalid_date_format(self):
        self.client.login(username="tester", password="treotreo")
        response = self.client.post(
            reverse("salesreporting"),
            {"products": ["1"], "from_date": "2007-30-07", "to_date": "30-07-2007"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("from_date", response.context["form"].errors)
        self.assertNotIn("sales", response.context)


class ProductIdListTests(TestCase):
    fixtures = ["initial_data"]

    def _form(self, products):
        return SalesReportForm({"products": products, "from_date": "01-01-2024", "to_date": "02-01-2024"})

    def _selected_ids(self, products):
        form = self._form(products)
        self.assertTrue(form.is_valid(), form.errors)
        return [p.pk for p in form.selected_products()]

    def test_space_separated_list(self):
        self.assertEqual(self._selected_ids(["123 1 2"]), [123, 1, 2])

    def test_comma_separated_list_with_whitespace(self):
        self.assertEqual(self._selected_ids([" 123,1 ,\n2 "]), [123, 1, 2])

    def test_list_mixed_with_searched_products(self):
        self.assertEqual(self._selected_ids(["2", "123 1"]), [2, 123, 1])

    def test_duplicates_are_ignored(self):
        self.assertEqual(self._selected_ids(["1 1", "1"]), [1])

    def test_unknown_id_in_list_is_an_error(self):
        form = self._form(["1 99999"])

        self.assertFalse(form.is_valid())
        self.assertIn("products", form.errors)

    def test_list_works_through_the_view(self):
        self.client.login(username="tester", password="treotreo")
        response = self.client.post(
            reverse("salesreporting"),
            {"products": "123 2", "from_date": "01-01-2024", "to_date": "02-01-2024"},
        )

        self.assertEqual(response.context["daily_products"], [(123, "Beer"), (2, "Flan")])


class ProductSearchWidgetTests(TestCase):
    fixtures = ["initial_data"]

    def setUp(self):
        self.widget = SalesReportForm().fields["products"].widget
        self.beer = Product.objects.get(pk=123)
        NamedProduct.objects.create(name="bajer", product=self.beer)

    def _search(self, term):
        return set(self.widget.filter_queryset(None, term).values_list("pk", flat=True))

    def test_search_by_id(self):
        self.assertIn(123, self._search("123"))

    def test_search_by_name(self):
        self.assertEqual(self._search("flan"), {2, 3})

    def test_search_by_name_is_case_insensitive(self):
        self.assertIn(123, self._search("BEER"))

    def test_search_by_alias(self):
        self.assertEqual(self._search("bajer"), {123})

    def test_search_by_partial_alias(self):
        self.assertIn(123, self._search("baj"))

    def test_empty_search_finds_nothing(self):
        self.assertEqual(self._search("  "), set())

    def test_label_shows_id_name_and_alias(self):
        self.assertEqual(self.widget.label_from_instance(self.beer), "123 - Beer [beer, bajer]")


class SalesPerDayReportTests(TestCase):
    fixtures = ["initial_data"]

    def setUp(self):
        self.client.login(username="tester", password="treotreo")
        self.member = Member.objects.get(pk=1)
        self.flan = Product.objects.get(pk=2)
        self.beer = Product.objects.get(pk=123)

    def _sell(self, product, when):
        with freeze_time(when):
            Sale.objects.create(member=self.member, product=product, price=product.price)

    def _report(self, products, from_date, to_date):
        return self.client.post(
            reverse("salesreporting"),
            {"products": products, "from_date": from_date, "to_date": to_date},
            follow=True,
        )

    def test_single_day_counts_sales_of_that_day(self):
        # Copenhagen is UTC+1 in winter
        self._sell(self.flan, "2024-01-09T22:59:00Z")  # 23:59 on the 9th, local
        self._sell(self.flan, "2024-01-09T23:01:00Z")  # 00:01 on the 10th, local
        self._sell(self.flan, "2024-01-10T12:00:00Z")
        self._sell(self.beer, "2024-01-10T13:00:00Z")
        self._sell(self.flan, "2024-01-10T23:01:00Z")  # 00:01 on the 11th, local

        response = self._report(["2", "123"], "10-01-2024", "10-01-2024")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["daily_products"], [(2, "Flan"), (123, "Beer")])
        self.assertEqual(response.context["daily_rows"], [(datetime.date(2024, 1, 10), [(2, 2), (1, 1)], (3, 3))])
        self.assertEqual(response.context["daily_totals"], [(2, 2), (1, 1), (3, 3)])
        self.assertEqual(response.context["sales"][-1][2], 3)

    def test_columns_follow_the_order_products_were_picked(self):
        response = self._report(["123", "2"], "10-01-2024", "10-01-2024")

        self.assertEqual(response.context["daily_products"], [(123, "Beer"), (2, "Flan")])

    def test_range_lists_each_day_with_sales(self):
        self._sell(self.flan, "2024-01-01T12:00:00Z")
        self._sell(self.flan, "2024-01-03T12:00:00Z")
        self._sell(self.flan, "2024-01-03T13:00:00Z")

        response = self._report(["2"], "01-01-2024", "05-01-2024")

        self.assertEqual(
            response.context["daily_rows"],
            [
                (datetime.date(2024, 1, 1), [(1, 1)], (1, 1)),
                (datetime.date(2024, 1, 3), [(2, 2)], (2, 2)),
            ],
        )
        self.assertEqual(response.context["daily_totals"], [(3, 3), (3, 3)])
        self.assertContains(response, "01-01-2024")

    def test_no_sales_gives_empty_breakdown(self):
        response = self._report(["2"], "01-01-2024", "05-01-2024")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["daily_rows"], [])
        self.assertContains(response, "Ingen salg af de valgte produkter i perioden.")

    def test_swapped_dates_are_reordered(self):
        self._sell(self.flan, "2024-01-03T12:00:00Z")

        response = self._report(["2"], "05-01-2024", "01-01-2024")

        self.assertEqual(response.context["from_date"], datetime.date(2024, 1, 1))
        self.assertEqual(response.context["to_date"], datetime.date(2024, 1, 5))
        self.assertEqual(response.context["daily_totals"], [(1, 1), (1, 1)])


class PurchaseCountTests(TestCase):
    fixtures = ["initial_data"]

    def setUp(self):
        self.client.login(username="tester", password="treotreo")
        self.room = Room.objects.get(pk=1)
        self.kresten = Member.objects.get(pk=321)
        self.jokke = Member.objects.get(pk=1)
        self.flan = Product.objects.get(pk=2)
        self.beer = Product.objects.get(pk=123)
        self.beer.comes_with_cup = True
        self.beer.save()
        self.porter = Product.objects.get(pk=1)  # no cup

    def _buy(self, member, products, when=None):
        order = Order.from_products(member=member, room=self.room, products=products)
        if when is None:
            order.execute()
        else:
            with freeze_time(when):
                order.execute()

    def _report(self, products, date, to_date=None, round_minutes=""):
        return self.client.post(
            reverse("salesreporting"),
            {"products": products, "from_date": date, "to_date": to_date or date, "round_minutes": round_minutes},
        )

    def _bar_night(self):
        # kresten buys for a group of 4, then refills his own cup twice
        self._buy(self.kresten, [self.beer] * 4, "2024-01-10T19:00:00Z")
        self._buy(self.kresten, [self.beer], "2024-01-10T19:30:00Z")
        self._buy(self.kresten, [self.beer], "2024-01-10T20:00:00Z")
        # jokke buys one for himself and, two minutes later, one for a friend, then refills later
        self._buy(self.jokke, [self.beer], "2024-01-10T19:00:00Z")
        self._buy(self.jokke, [self.beer], "2024-01-10T19:02:00Z")
        self._buy(self.jokke, [self.beer], "2024-01-10T20:00:00Z")

    def test_cup_estimate_uses_largest_round_per_person(self):
        self._bar_night()

        response = self._report(["123"], "10-01-2024")

        rows, totals = response.context["cup_estimate"]
        # (day, unique buyers, units sold, estimated cups): kresten 4 cups, jokke 2 cups
        self.assertEqual(rows, [(datetime.date(2024, 1, 10), 2, 9, 6)])
        self.assertEqual(totals, (2, 9, 6))
        self.assertEqual(response.context["round_minutes"], 5)

    def test_shorter_round_window_splits_rounds(self):
        self._bar_night()

        response = self._report(["123"], "10-01-2024", round_minutes="1")

        # jokke's purchases two minutes apart are now separate, so he only has his own cup
        self.assertEqual(response.context["cup_estimate"][1], (2, 9, 5))

    def test_cups_are_estimated_per_day(self):
        self._buy(self.kresten, [self.beer] * 2, "2024-01-10T19:00:00Z")
        self._buy(self.kresten, [self.beer], "2024-01-11T19:00:00Z")

        response = self._report(["123"], "10-01-2024", "11-01-2024")

        rows, totals = response.context["cup_estimate"]
        self.assertEqual(rows, [(datetime.date(2024, 1, 10), 1, 2, 2), (datetime.date(2024, 1, 11), 1, 1, 1)])
        self.assertEqual(totals, (2, 3, 3))

    def test_selected_products_share_cups(self):
        self.flan.comes_with_cup = True
        self.flan.save()
        self._buy(self.kresten, [self.beer], "2024-01-10T19:00:00Z")
        self._buy(self.kresten, [self.flan], "2024-01-10T19:01:00Z")

        response = self._report(["123", "2"], "10-01-2024")

        self.assertEqual(response.context["cup_estimate"][1], (1, 2, 2))

    def test_products_without_cup_are_not_counted(self):
        self._buy(self.kresten, [self.beer], "2024-01-10T19:00:00Z")
        self._buy(self.kresten, [self.porter] * 3, "2024-01-10T19:01:00Z")  # e.g. Somersby: no cup

        response = self._report(["123", "1"], "10-01-2024")

        self.assertEqual(response.context["cup_products"], [self.beer])
        self.assertEqual(response.context["cup_estimate"][1], (1, 1, 1))
        # the other tables still count everything
        self.assertEqual(response.context["daily_totals"][-1], (4, 2))

    def test_no_cup_products_selected(self):
        self._buy(self.kresten, [self.porter] * 3, "2024-01-10T19:00:00Z")

        response = self._report(["1"], "10-01-2024")

        self.assertEqual(response.context["cup_estimate"], ([], (0, 0, 0)))
        self.assertContains(response, "Ingen af de valgte produkter udleveres i en kop.")

    def test_invalid_round_window_is_rejected(self):
        response = self._report(["123"], "10-01-2024", round_minutes="0")

        self.assertIn("round_minutes", response.context["form"].errors)

    def test_buying_several_at_once_is_one_purchase(self):
        self._buy(self.kresten, [self.beer] * 4, "2024-01-10T12:00:00Z")  # beer:4
        self._buy(self.kresten, [self.beer], "2024-01-10T12:05:00Z")  # one more, later
        self._buy(self.jokke, [self.beer], "2024-01-10T12:00:00Z")  # someone else, same moment

        response = self._report(["123"], "10-01-2024")

        self.assertEqual(response.context["daily_rows"], [(datetime.date(2024, 1, 10), [(6, 3)], (6, 3))])
        self.assertEqual(response.context["sales"][0][2:4], (6, 3))
        self.assertEqual(response.context["purchase_sizes"], [(1, [2], 2), (4, [1], 1)])

    def test_quick_repeat_purchase_is_a_separate_purchase(self):
        self._buy(self.kresten, [self.beer] * 4, "2024-01-10T12:00:00Z")
        self._buy(self.kresten, [self.beer], "2024-01-10T12:00:01Z")  # one second later

        response = self._report(["123"], "10-01-2024")

        self.assertEqual(response.context["purchase_sizes"], [(1, [1], 1), (4, [1], 1)])

    def test_mixed_order_counts_one_purchase_per_product(self):
        self._buy(self.kresten, [self.beer, self.beer, self.flan], "2024-01-10T12:00:00Z")  # beer:2 flan

        response = self._report(["123", "2"], "10-01-2024")

        self.assertEqual(response.context["daily_totals"], [(2, 1), (1, 1), (3, 2)])
        self.assertEqual(response.context["purchase_sizes"], [(1, [0, 1], 1), (2, [1, 0], 1)])

    def test_real_order_without_frozen_clock_is_one_purchase(self):
        # Without freezegun every sale in the order gets its own (microsecond-different) timestamp
        self._buy(self.kresten, [self.beer] * 4)

        response = self._report(["123"], timezone.localdate().strftime("%d-%m-%Y"))

        self.assertEqual(response.context["daily_totals"], [(4, 1), (4, 1)])
        self.assertEqual(response.context["purchase_sizes"], [(4, [1], 1)])


class RazziaTests(TestCase):
    fixtures = ["initial_data"]

    def test_bread_razzia_can_create_new(self):
        previous_number_razzias = BreadRazzia.objects.filter(razzia_type=BreadRazzia.BREAD).count()

        self.client.login(username="tester", password="treotreo")
        response = self.client.get(reverse("razzia_new_BR"), follow=True)
        last_url, status_code = response.redirect_chain[-1]

        current_number_razzias = BreadRazzia.objects.filter(razzia_type=BreadRazzia.BREAD).count()

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "admin/stregsystem/razzia/bread.html")
        self.assertEqual(current_number_razzias, previous_number_razzias + 1)

    def test_foobar_razzia_can_create_new(self):
        previous_number_razzias = BreadRazzia.objects.filter(razzia_type=BreadRazzia.FOOBAR).count()

        self.client.login(username="tester", password="treotreo")
        response = self.client.get(reverse("razzia_new_FB"), follow=True)
        last_url, status_code = response.redirect_chain[-1]

        current_number_razzias = BreadRazzia.objects.filter(razzia_type=BreadRazzia.FOOBAR).count()

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "admin/stregsystem/razzia/foobar.html")
        self.assertEqual(current_number_razzias, previous_number_razzias + 1)

    def test_bread_razzia_member_can_only_register_once(self):
        self.client.login(username="tester", password="treotreo")
        response = self.client.get(reverse("razzia_new_BR"), follow=True)
        razzia_url, _ = response.redirect_chain[-1]

        response_add_1 = self.client.post(razzia_url, {"username": "jokke"}, follow=True)

        response_add_2 = self.client.post(razzia_url, {"username": "jokke"}, follow=True)

        self.assertEqual(response_add_1.status_code, 200)
        self.assertEqual(response_add_2.status_code, 200)
        self.assertTemplateUsed(response, "admin/stregsystem/razzia/bread.html")
        self.assertNotContains(response_add_1, "already checked in", status_code=200)
        self.assertContains(response_add_2, "already checked in", status_code=200)

    def test_foobar_razzia_member_can_register_multiple_times(self):
        with freeze_time() as frozen_datetime:
            self.client.login(username="tester", password="treotreo")
            response = self.client.get(reverse("razzia_new_FB"), follow=True)
            razzia_url, _ = response.redirect_chain[-1]

            response_members_0 = self.client.get(razzia_url + "members", follow=True)

            response_add_1 = self.client.post(razzia_url, {"username": "jokke"}, follow=True)
            frozen_datetime.tick(delta=datetime.timedelta(hours=1, minutes=1))
            response_add_2 = self.client.post(razzia_url, {"username": "jokke"}, follow=True)

            response_members_2 = self.client.get(razzia_url + "members", follow=True)

            self.assertEqual(response_add_1.status_code, 200)
            self.assertEqual(response_add_2.status_code, 200)
            self.assertTemplateUsed(response_add_1, "admin/stregsystem/razzia/foobar.html")
            self.assertTemplateUsed(response_add_2, "admin/stregsystem/razzia/foobar.html")
            self.assertNotContains(response_add_1, "last checked in at", status_code=200)
            self.assertContains(response_add_2, "last checked in at", status_code=200)
            self.assertContains(response_members_0, "0 fember(s)", status_code=200)
            self.assertContains(response_members_2, "2 fember(s)", status_code=200)

    def test_razzia_registered_member_is_in_member_list(self):
        self.client.login(username="tester", password="treotreo")
        response = self.client.get(reverse("razzia_new_BR"), follow=True)
        razzia_url, _ = response.redirect_chain[-1]

        response_add = self.client.post(razzia_url, {"username": "jokke"}, follow=True)

        response_members = self.client.get(razzia_url + "members", follow=True)

        self.assertEqual(response_add.status_code, 200)
        self.assertTemplateUsed(response_members, "admin/stregsystem/razzia/members.html")
        self.assertContains(response_members, "jokke", status_code=200)
