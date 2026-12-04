import datetime
from collections import Counter

import pytz
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import permission_required
from django.db.models import Count, Sum
from django.db.models.functions import TruncDay
from django.forms import fields
from django.forms.widgets import SelectDateWidget
from django.http import JsonResponse
from django.shortcuts import redirect, render, get_object_or_404
from django.urls import reverse
from django.utils import dateparse, timezone
from stregreport.forms import CategoryReportForm, SalesReportForm
from stregsystem.models import Category, Member, Product, Sale
from stregreport.models import BreadRazzia, RazziaEntryOld
from stregsystem.templatetags.stregsystem_extras import money

# Purchases by one member closer than this are one round (bought for a group), used for estimating cups
DEFAULT_ROUND_MINUTES = 5


@permission_required("stregsystem.access_sales_reports")
def reports(request):
    return render(request, 'admin/stregsystem/report/index.html', locals())


reports = staff_member_required(reports)


@permission_required("stregsystem.access_sales_reports")
def sales(request):
    today = timezone.localdate()
    form = SalesReportForm(
        request.POST if request.method == 'POST' else None,
        initial={'from_date': today.replace(day=1), 'to_date': today, 'round_minutes': DEFAULT_ROUND_MINUTES},
    )
    context = {'form': form}
    if form.is_valid():
        from_date = form.cleaned_data['from_date']
        to_date = form.cleaned_data['to_date']
        round_minutes = form.cleaned_data['round_minutes'] or DEFAULT_ROUND_MINUTES
        context.update(sales_report(form.selected_products(), from_date, to_date, round_minutes))
        context.update({'from_date': from_date, 'to_date': to_date})
    return render(request, 'admin/stregsystem/report/sales.html', context)


sales = staff_member_required(sales)


@permission_required("stregreport.host_razzia")
def razzia(request, razzia_id, razzia_type=BreadRazzia.BREAD, title=None):
    if request.method == 'POST':
        return razzia_view_single(request, razzia_id, request.POST['username'], razzia_type=razzia_type, title=title)
    else:
        return razzia_view_single(request, razzia_id, None, razzia_type=razzia_type, title=title)


def _sales_to_user_in_period(username, start_date, end_date, product_list, product_dict):
    result = (
        Product.objects.filter(
            sale__member__username__iexact=username,
            id__in=product_list,
            sale__timestamp__gte=start_date,
            sale__timestamp__lte=end_date,
        )
        .annotate(cnt=Count("id"))
        .values_list("name", "cnt")
    )

    products_bought = {product: count for product, count in result}

    return {product: products_bought.get(product, 0) for product in product_dict}


@permission_required("stregreport.host_razzia")
def razzia_view_single(request, razzia_id, queryname, razzia_type=BreadRazzia.BREAD, title=None):
    razzia = get_object_or_404(BreadRazzia, pk=razzia_id, razzia_type=razzia_type)

    templates = {
        BreadRazzia.BREAD: 'admin/stregsystem/razzia/bread.html',
        BreadRazzia.FOOBAR: 'admin/stregsystem/razzia/foobar.html',
        BreadRazzia.FNUGFALD: 'admin/stregsystem/razzia/fnugfald.html',
    }

    if queryname is None:
        return render(request, templates[razzia_type], locals())

    try:
        member = Member.objects.get(username__iexact=queryname, active=True)
    except Member.DoesNotExist:
        return render(request, template, locals())

    if razzia_type == BreadRazzia.FNUGFALD:
        username = queryname
        member_name = member.firstname + " " + member.lastname
        start_date = dateparse.parse_date("2023-9-15")
        end_date = dateparse.parse_date("2023-11-4")
        product_list = [1910]
        product_dict = {k.name: 0 for k in Product.objects.filter(id__in=product_list)}
        sales_to_user = _sales_to_user_in_period(queryname, start_date, end_date, product_list, product_dict)
        items_bought = sales_to_user.items()

        try:
            item_bought_count = sales_to_user[list(sales_to_user.keys())[0]]
            if item_bought_count == 0:
                return render(request, templates[razzia_type], locals())
        except IndexError:
            return render(request, templates[razzia_type], locals())

    entries = list(razzia.razziaentryold_set.filter(member__pk=member.pk).order_by('-time'))
    already_checked_in = len(entries) > 0
    wait_time = datetime.timedelta(minutes=30)
    if already_checked_in:
        last_entry = entries[0]
        within_wait = last_entry.time > timezone.now() - wait_time
    # if member has already checked in within the last hour, don't allow another check in
    if (
        already_checked_in
        and within_wait
        and (razzia_type == BreadRazzia.FOOBAR or razzia_type == BreadRazzia.FNUGFALD)
    ):
        drunkard = True
        # time until next check in is legal
        remaining_time_secs = int(((last_entry.time + wait_time) - timezone.now()).total_seconds() % 60)
        remaining_time_mins = int(((last_entry.time + wait_time) - timezone.now()).total_seconds() // 60)
    if not already_checked_in or (
        (razzia_type == BreadRazzia.FOOBAR or razzia_type == BreadRazzia.FNUGFALD) and not within_wait
    ):
        RazziaEntryOld(member=member, razzia=razzia).save()

    return render(request, templates[razzia_type], locals())


@permission_required("stregreport.host_razzia")
def razzia_menu(request, razzia_type=BreadRazzia.BREAD, new_text=None, title=None):
    razzias = BreadRazzia.objects.filter(razzia_type=razzia_type).order_by('-pk')[:3]
    if len(razzias) == 0:
        return redirect('razzia_new_' + razzia_type)
    return render(request, 'admin/stregsystem/razzia/menu.html', locals())


@permission_required("stregreport.host_razzia")
def new_razzia(request, razzia_type=BreadRazzia.BREAD):
    razzia = BreadRazzia(razzia_type=razzia_type)
    razzia.save()

    views = {BreadRazzia.BREAD: 'bread_view', BreadRazzia.FOOBAR: 'foobar_view', BreadRazzia.FNUGFALD: 'fnugfald_view'}

    return redirect(views[razzia_type], razzia_id=razzia.pk)


@permission_required("stregreport.host_razzia")
def razzia_members(request, razzia_id, razzia_type=BreadRazzia.BREAD, title=None):
    razzia = get_object_or_404(BreadRazzia, pk=razzia_id, razzia_type=razzia_type)
    return render(request, 'admin/stregsystem/razzia/members.html', locals())


razzia = staff_member_required(razzia)
razzia_view_single = staff_member_required(razzia_view_single)
new_razzia = staff_member_required(new_razzia)
razzia_members = staff_member_required(razzia_members)


@permission_required("stregreport.host_razzia")
def razzia_view(request):
    default_start = timezone.now().today() - datetime.timedelta(days=-180)
    default_end = timezone.now().today()
    start = request.GET.get('start', default_start.isoformat())
    end = request.GET.get('end', default_end.isoformat())
    products = request.GET.get('products', "")
    username = request.GET.get('username', "")
    title = request.GET.get('razzia_title', "Razzia!")

    try:
        product_list = [int(p) for p in products.split(",")]
    except ValueError:
        return render(request, 'admin/stregsystem/razzia/error_wizarderror.html', {})

    product_dict = {k.name: 0 for k in Product.objects.filter(id__in=product_list)}
    if len(product_list) != len(product_dict.items()):
        return render(request, 'admin/stregsystem/razzia/error_wizarderror.html', {})

    try:
        user = Member.objects.get(username__iexact=username, active=True)
    except (Member.DoesNotExist, Member.MultipleObjectsReturned):
        return render(
            request,
            'admin/stregsystem/razzia/wizard_view.html',
            {'start': start, 'end': end, 'products': products, 'username': username, 'razzia_title': title},
        )

    start_date = dateparse.parse_date(start)
    end_date = dateparse.parse_date(end)
    sales_to_user = _sales_to_user_in_period(username, start_date, end_date, product_list, product_dict)

    return render(
        request,
        'admin/stregsystem/razzia/wizard_view.html',
        {
            'razzia_title': title,
            'username': username,
            'start': start,
            'end': end,
            'products': products,
            'member_name': user.firstname + " " + user.lastname,
            'items_bought': sales_to_user.items(),
        },
    )


razzia_view = staff_member_required(razzia_view)


@permission_required("stregreport.host_razzia")
def razzia_wizard(request):
    if request.method == 'POST':
        return redirect(
            reverse("razzia_view")
            + "?start={0}-{1}-{2}&end={3}-{4}-{5}&products={6}&username=&razzia_title={7}".format(
                int(request.POST['start_year']),
                int(request.POST['start_month']),
                int(request.POST['start_day']),
                int(request.POST['end_year']),
                int(request.POST['end_month']),
                int(request.POST['end_day']),
                request.POST.get('products'),
                request.POST.get('razzia_title'),
            )
        )

    suggested_start_date = timezone.now() - datetime.timedelta(days=-180)
    suggested_end_date = timezone.now()

    start_date_picker = fields.DateField(
        widget=SelectDateWidget(years=[x for x in range(2000, timezone.now().year + 1)])
    )
    end_date_picker = fields.DateField(widget=SelectDateWidget(years=[x for x in range(2000, timezone.now().year + 1)]))

    return render(
        request,
        'admin/stregsystem/razzia/wizard.html',
        {
            'start_date_picker': start_date_picker.widget.render("start", suggested_start_date),
            'end_date_picker': end_date_picker.widget.render("end", suggested_end_date),
        },
    )


razzia_wizard = staff_member_required(razzia_wizard)


def ranks(request, year=None):
    if year:
        return ranks_for_year(request, int(year))
    else:
        return ranks_for_year(request, next_fjule_party_year())


ranks = staff_member_required(ranks)


def sales_report(products, from_date, to_date, round_minutes=DEFAULT_ROUND_MINUTES):
    """Sales of the given products in the whole local (Europe/Copenhagen) days from_date..to_date, both included."""
    period_start = _start_of_local_day(from_date)
    period_end = _start_of_local_day(to_date + datetime.timedelta(days=1))
    ids = [p.pk for p in products]
    purchases = group_into_purchases(ids, period_start, period_end)
    # Only products handed out in a cup count towards the cup estimate
    cup_products = [p for p in products if p.comes_with_cup]
    cup_product_ids = {p.pk for p in cup_products}

    purchases_per_product = Counter(product_id for _, product_id, _, _ in purchases)
    result = Product.objects.filter(
        id__in=ids,
        sale__timestamp__gte=period_start,
        sale__timestamp__lt=period_end,
    ).annotate(Count('sale'), Sum('sale__price'))
    sales = []
    total_count = 0
    total_purchases = 0
    total_price = 0
    for r in result:
        sales.append((r.pk, r.name, r.sale__count, purchases_per_product[r.pk], money(r.sale__price__sum)))
        total_count += r.sale__count
        total_purchases += purchases_per_product[r.pk]
        total_price += r.sale__price__sum
    sales.append(('', 'TOTAL', total_count, total_purchases, money(total_price)))

    daily_products, daily_rows, daily_totals = sales_per_day(ids, purchases)
    return {
        'sales': sales,
        'daily_products': daily_products,
        'daily_rows': daily_rows,
        'daily_totals': daily_totals,
        'purchase_sizes': purchase_sizes(daily_products, purchases),
        'cup_products': cup_products,
        'cup_estimate': estimate_cups(
            [p for p in purchases if p[1] in cup_product_ids], datetime.timedelta(minutes=round_minutes)
        ),
        'round_minutes': round_minutes,
    }


# A purchase of e.g. 4 of a product ("fadøl:4") is stored as 4 separate sales, with timestamps
# microseconds apart. Sales of the same product by the same member this close together are one purchase.
PURCHASE_MAX_GAP = datetime.timedelta(milliseconds=250)


def group_into_purchases(ids, period_start, period_end):
    """
    Groups the sales of the given products in [period_start, period_end) into purchases.

    Returns a list of (member_id, product_id, timestamp of first sale, number of units bought).
    """
    sales = (
        Sale.objects.filter(product_id__in=ids, timestamp__gte=period_start, timestamp__lt=period_end)
        .order_by('member_id', 'product_id', 'timestamp')
        .values_list('member_id', 'product_id', 'timestamp')
    )
    purchases = []
    previous = None
    for member_id, product_id, timestamp in sales:
        if (
            previous is not None
            and previous[0] == member_id
            and previous[1] == product_id
            and timestamp - previous[2] <= PURCHASE_MAX_GAP
        ):
            purchases[-1][3] += 1
        else:
            purchases.append([member_id, product_id, timestamp, 1])
        previous = (member_id, product_id, timestamp)
    return [tuple(p) for p in purchases]


def _start_of_local_day(date):
    return timezone.make_aware(datetime.datetime(date.year, date.month, date.day))


def sales_per_day(ids, purchases):
    """
    Counts units sold and purchases of each of the given products per local calendar day.

    Returns (products, rows, totals) where
      products is the list of (id, name) columns, in the order the ids were given,
      rows is a list of (date, [(units, purchases) per product], (units, purchases) that day)
        for every day with at least one sale, oldest first,
      totals is [(units, purchases) per product] + [(units, purchases) in total].
    A purchase is counted on the day of its first unit.
    """
    names = dict(Product.objects.filter(id__in=ids).values_list('id', 'name'))
    product_ids = [i for i in dict.fromkeys(ids) if i in names]
    products = [(i, names[i]) for i in product_ids]

    per_day = {}
    for _, product_id, timestamp, units in purchases:
        day = timezone.localtime(timestamp).date()
        counts = per_day.setdefault(day, {}).setdefault(product_id, [0, 0])
        counts[0] += units
        counts[1] += 1

    rows = []
    totals = [(0, 0)] * len(product_ids)
    for day in sorted(per_day):
        counts = [tuple(per_day[day].get(pid, (0, 0))) for pid in product_ids]
        totals = [(tu + u, tp + p) for (tu, tp), (u, p) in zip(totals, counts)]
        rows.append((day, counts, _sum_pairs(counts)))
    return products, rows, totals + [_sum_pairs(totals)]


def _sum_pairs(pairs):
    return (sum(u for u, _ in pairs), sum(p for _, p in pairs))


def purchase_sizes(products, purchases):
    """
    How many units were bought at a time.

    Returns a list of (units per purchase, [purchases of that size per product], purchases of that size in total),
    smallest size first.
    """
    sizes = {}
    for _, product_id, _, units in purchases:
        sizes.setdefault(units, Counter())[product_id] += 1
    return [(size, [sizes[size][pid] for pid, _ in products], sum(sizes[size].values())) for size in sorted(sizes)]


def estimate_cups(purchases, round_gap):
    """
    Estimates how many cups were handed out for the given purchases (of products that come with a cup).

    Model: everybody keeps and refills their own cup. Purchases by one member less than round_gap apart
    (counted from the previous purchase) are one round, bought for a group, so each unit is a different person.
    A member's cups for a day are therefore the units in their largest round that day.

    Returns (rows, totals) where rows is a list of
    (date, unique buyers, units sold, estimated cups) per local day, oldest first,
    and totals is (sum of daily unique buyers, units sold, estimated cups).
    Unique buyers is the least possible number of cups, units sold the most.
    """
    purchases_by_member_day = {}
    for member_id, _, timestamp, units in purchases:
        key = (timezone.localtime(timestamp).date(), member_id)
        purchases_by_member_day.setdefault(key, []).append((timestamp, units))

    per_day = {}
    for (day, _), member_purchases in purchases_by_member_day.items():
        member_purchases.sort()
        largest_round = 0
        current_round = 0
        previous_time = None
        for timestamp, units in member_purchases:
            if previous_time is not None and timestamp - previous_time < round_gap:
                current_round += units
            else:
                current_round = units
            largest_round = max(largest_round, current_round)
            previous_time = timestamp
        buyers, units_sold, cups = per_day.get(day, (0, 0, 0))
        per_day[day] = (buyers + 1, units_sold + sum(u for _, u in member_purchases), cups + largest_round)

    rows = [(day,) + per_day[day] for day in sorted(per_day)]
    totals = tuple(sum(row[i] for row in rows) for i in (1, 2, 3))
    return rows, totals


# renders stats for the year starting at first friday in december (year - 1) to the first friday in december (year)
# both at 10 o'clock
@permission_required("stregsystem.access_sales_reports")
def ranks_for_year(request, year):
    FORMAT = '%d/%m/%Y kl. %H:%M'
    from_time = fjule_party(year - 1)
    to_time = fjule_party(year)

    kr_stat_list = sale_money_rank(from_time, to_time)

    stat_lists = []
    for cat in Category.objects.all():
        stat_lists.append((cat.name, sale_product_rank(get_product_ids_from_category(cat), from_time, to_time)))

    from_time_string = from_time.strftime(FORMAT)
    to_time_string = to_time.strftime(FORMAT)
    current_date = timezone.now()
    show_next_year = year < current_date.year
    is_ongoing = current_date > from_time and current_date <= to_time
    last_year = year - 1
    next_year = year + 1

    return render(request, 'admin/stregsystem/report/ranks.html', locals())


# gives a list of member objects, with the additional field sale__count, with the number of sales which are in the parameter id
def sale_product_rank(ids, from_time, to_time, rank_limit=10):
    stat_list = (
        Member.objects.filter(sale__timestamp__gt=from_time, sale__timestamp__lte=to_time, sale__product__in=ids)
        .annotate(Count('sale'))
        .order_by('-sale__count', 'username')[:rank_limit]
    )
    return stat_list


# gives a list of member object, with the additional field sale__price__sum__formatted which is the number of money spent in the period given.
def sale_money_rank(from_time, to_time, rank_limit=10):
    stat_list = (
        Member.objects.filter(active=True, sale__timestamp__gt=from_time, sale__timestamp__lte=to_time)
        .annotate(Sum('sale__price'))
        .order_by('-sale__price__sum', 'username')[:rank_limit]
    )
    for member in stat_list:
        member.sale__price__sum__formatted = money(member.sale__price__sum)
    return stat_list


def get_product_ids_from_category(category):
    return category.product_set.values_list('id', flat=True)


# year of the last fjuleparty
def last_fjule_party_year():
    current_date = timezone.now()
    fjule_party_this_year = fjule_party(current_date.year)
    if current_date > fjule_party_this_year:
        return current_date.year
    return current_date.year - 1


# year of the next fjuleparty
def next_fjule_party_year():
    current_date = timezone.now()
    fjule_party_this_year = fjule_party(current_date.year)
    if current_date <= fjule_party_this_year:
        return current_date.year
    return current_date.year + 1


# date of fjuleparty (first friday of december) for the given year at
# 10 o'clock
def fjule_party(year):
    first_december = timezone.datetime(year, 12, 1, 22, tzinfo=pytz.timezone("Europe/Copenhagen"))
    days_to_add = (11 - first_december.weekday()) % 7
    return first_december + datetime.timedelta(days=days_to_add)


@permission_required("stregsystem.access_sales_reports")
def daily(request):
    current_date = timezone.now().replace(hour=0, minute=0, second=0)
    latest_sales = Sale.objects.prefetch_related('product', 'member').order_by('-timestamp')[:7]
    top_today = (
        Product.objects.filter(sale__timestamp__gt=current_date).annotate(Count('sale')).order_by('-sale__count')[:7]
    )

    startTime_day = timezone.now() - datetime.timedelta(hours=24)
    revenue_day = (Sale.objects.filter(timestamp__gt=startTime_day).aggregate(Sum("price"))["price__sum"]) or 0.0
    startTime_month = timezone.now() - datetime.timedelta(days=30)
    revenue_month = (Sale.objects.filter(timestamp__gt=startTime_month).aggregate(Sum("price"))["price__sum"]) or 0.0
    top_month_category = (
        Category.objects.filter(product__sale__timestamp__gt=startTime_month)
        .annotate(sale=Count("product__sale"))
        .order_by("-sale")[:7]
    )

    return render(request, 'admin/stregsystem/report/daily.html', locals())


def sales_api(request):
    startTime_month = timezone.now() - datetime.timedelta(days=30)
    qs = (
        Sale.objects.filter(timestamp__gt=startTime_month)
        .annotate(day=TruncDay('timestamp'))
        .values('day')
        .annotate(c=Count('*'))
        .annotate(r=Sum('price'))
    )
    db_sales = {i["day"].date(): (i["c"], money(i["r"])) for i in qs}
    base = timezone.now().date()
    date_list = [base - datetime.timedelta(days=x) for x in range(0, 30)]

    sales_list = []
    revenue_list = []
    for date in date_list:
        if date in db_sales:
            sales, revenue = db_sales[date]
            sales_list.append(sales)
            revenue_list.append(revenue)
        else:
            sales_list.append(0)
            revenue_list.append(0)

    items = {
        "day": date_list,
        "sales": sales_list,
        "revenue": revenue_list,
    }
    return JsonResponse(items)


daily = staff_member_required(daily)


@permission_required("stregsystem.access_sales_reports")
def user_purchases_in_categories(request):
    form = CategoryReportForm()
    data = None
    header = None
    if request.method == 'POST':
        form = CategoryReportForm(request.POST)
        if form.is_valid():
            categories = form.cleaned_data['categories']

            # @SPEED: This is not a good solution for maximum speed,
            # however neither is using MySQL. Django doesn't want to
            # group by category_id correctly.
            # -- Troels 2017-10-04

            user_sales_per_category = {}
            for c in categories:
                user_sales_per_category_q = (
                    Member.objects.filter(sale__product__categories=c)
                    .annotate(sales=Count("*"))
                    .order_by("sale__product__categories")
                    .values_list(
                        "id",
                        "sales",
                        "sale__product__categories__name",
                    )
                )

                for user_id, sale_count, category_name in user_sales_per_category_q:
                    if user_id not in user_sales_per_category:
                        user_sales_per_category[user_id] = {}
                    user_sales_per_category[user_id][category_name] = sale_count

            users = (
                Member.objects.filter(sale__product__categories__in=categories)
                .annotate(total_sales=Count("*"))
                .order_by("-total_sales")
                .values_list(
                    "id",
                    "username",
                    "total_sales",
                )
            )

            header = categories.values_list("name", flat=True)
            data = []
            for user_id, username, total_sales in users:
                category_assoc = []
                for h in header:
                    this_sales = user_sales_per_category[user_id]
                    if h in this_sales:
                        category_assoc.append(this_sales[h])
                    else:
                        category_assoc.append(0)
                data.append((username, total_sales, category_assoc))

    return render(
        request,
        'admin/stregsystem/report/user_purchases_in_categories.html',
        {
            "form": form,
            "data": data,
            "header": header,
        },
    )
