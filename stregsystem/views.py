import datetime
import io
import json
import re
from typing import List, Type, Tuple
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse

import pytz
import qrcode
import qrcode.image.svg
from django import forms
from django.conf import settings
from collections import (
    Counter,
    namedtuple,
)

from django.core.paginator import Paginator
from django.contrib import messages
from django.contrib.admin.models import LogEntry, CHANGE
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import permission_required, login_required
from django.contrib.auth.models import User
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.contrib.contenttypes.models import ContentType
from django.core import management
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Q, Count, Sum, QuerySet
from django.forms import modelformset_factory
from django.http import HttpResponsePermanentRedirect, HttpResponseBadRequest, JsonResponse, Http404
from django.shortcuts import get_object_or_404, render, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import get_random_string
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django_select2 import forms as s2forms

from stregreport.views import fjule_party

from stregsystem import parser
from stregsystem.models import (
    Member,
    Payment,
    News,
    NoMoreInventoryError,
    Order,
    Product,
    Room,
    Sale,
    StregForbudError,
    MobilePayment,
    PendingSignup,
    Category,
    NamedProduct,
    ApprovalModel,
    ProductNote,
    Intent,
)
from stregsystem.templatetags.stregsystem_extras import money
from stregsystem.utils import (
    make_active_productlist_query,
    qr_code,
    mobilepay_launch_uri,
    make_room_specific_query,
    make_unprocessed_mobilepayment_query,
    parse_csv_and_create_mobile_payments,
    PaymentToolException,
    make_unprocessed_signups_query,
)

from .booze import ballmer_peak
from .caffeine import caffeine_mg_to_coffee_cups
from .forms import (
    AdminOnboardingMemberForm,
    AdminOnboardingOptionsForm,
    PaymentToolForm,
    QRPaymentForm,
    PurchaseForm,
    SignupForm,
    RankingDateForm,
    SignupToolForm,
)
from .mail import send_admin_onboarding_mail
from .management.commands.autopayment import submit_filled_mobilepayments
from .purchase_heatmap import (
    prepare_heatmap_template_context,
)

MINIMUM_TOPUP_AMOUNT = 5000
LOW_BALANCE_THRESHOLD = 5000


def __get_news():
    try:
        current_time = timezone.now()
        return News.objects.filter(stop_date__gte=current_time, pub_date__lte=current_time).order_by('?').first()
    except News.DoesNotExist:
        return None


def __get_productlist(room_id):
    return make_active_productlist_query(Product.objects).filter(make_room_specific_query(room_id))


def __get_active_notes_for_product(product):
    return ProductNote.objects.filter(
        (Q(products=product))
        & (Q(active=True))
        & (Q(start_date__isnull=True) | Q(start_date__lte=timezone.now()))
        & (Q(end_date__isnull=True) | Q(end_date__gte=timezone.now()))
    )


def roomindex(request):
    return HttpResponsePermanentRedirect('/1/')


#    room_list = Room.objects.all().order_by('name', 'description')
#    return render(request, 'stregsystem/roomindex.html', {'room_list': room_list})


def index(request, room_id):
    room = get_object_or_404(Room, pk=int(room_id))
    ProductNotePair = namedtuple('ProductNotePair', 'product note')
    product_note_pair_list = [
        ProductNotePair(product, __get_active_notes_for_product(product)) for product in __get_productlist(room_id)
    ]
    news = __get_news()
    return render(request, 'stregsystem/index.html', locals())


def _pre_process(buy_string):
    items = buy_string.split(' ')
    _items = [items[0]]

    for item in items[1:]:
        if type(item) is not int:
            _item = NamedProduct.objects.filter(name=item.split(':')[0].lower() if ':' in item else item)
            if _item:
                item = item.replace(item.split(':')[0], str(_item.get().product.pk))
        _items.append(str(item))

    return ' '.join(_items)


def sale(request, room_id):
    room = get_object_or_404(Room, pk=room_id)
    news = __get_news()
    product_list = __get_productlist(room_id)
    ProductNotePair = namedtuple('ProductNotePair', 'product note')
    product_note_pair_list = [
        ProductNotePair(product, __get_active_notes_for_product(product)) for product in __get_productlist(room_id)
    ]

    buy_string = request.POST['quickbuy'].strip()
    # Handle empty line
    if buy_string == "":
        return render(request, 'stregsystem/index.html', locals())
    # Extract username and product ids
    try:
        username, bought_ids = parser.parse(_pre_process(buy_string))
    except parser.QuickBuyError as err:
        values = {
            'correct': err.parsed_part,
            'incorrect': err.failed_part,
            'error_ptr': '~' * (len(err.parsed_part)) + '^',
            'error_msg': ' ' * (len(err.parsed_part) - 4) + 'Fejl her',
            'room': room,
        }
        return render(request, 'stregsystem/error_invalidquickbuy.html', values)
    # Fetch member from DB
    try:
        member = Member.objects.get(username__iexact=username, active=True)
    except Member.DoesNotExist:
        return render(request, 'stregsystem/error_usernotfound.html', locals())

    if not member.signup_due_paid:
        return render(request, 'stregsystem/error_signupdue.html', locals())

    if not member.signup_approved():
        return render(request, 'stregsystem/error_signup_not_approved.html', locals())

    if len(bought_ids):
        return quicksale(request, room, member, bought_ids)
    else:
        return usermenu(request, room, member, None)


def _multibuy_hint(now, member):
    # Get a timestamp to fetch sales for the member for the last 60 sec
    earliest_recent_sale = now - datetime.timedelta(seconds=60)
    # get the sales with this timestamp
    recent_sales = Sale.objects.filter(member=member, timestamp__gt=earliest_recent_sale)
    number_of_recent_distinct_sales = recent_sales.values('timestamp').distinct().count()
    recent_unique_sales = recent_sales.values('product').distinct().annotate(total=Count('product'))

    # add hint for multibuy
    if number_of_recent_distinct_sales > 1:
        sale_dict = {}
        for unique_sale in recent_unique_sales:
            sale_dict[str(unique_sale['product'])] = unique_sale['total']
        sale_hints = ["<span class=\"username\">{}</span>".format(member.username)]
        if all(sale_count == 1 for sale_count in sale_dict.values()):
            return (False, None)
        for key in sale_dict:
            if sale_dict[key] > 1:
                sale_hints.append("{}:{}".format(key, sale_dict[key]))
            else:
                sale_hints.append(key)
        return (True, ' '.join(sale_hints))

    return (False, None)


def quicksale(request, room, member: Member, bought_ids):
    news = __get_news()
    product_list = __get_productlist(room.id)
    ProductNotePair = namedtuple('ProductNotePair', 'product note')
    product_note_pair_list = [
        ProductNotePair(product, __get_active_notes_for_product(product)) for product in __get_productlist(room.id)
    ]
    now = timezone.now()

    # Retrieve products and construct transaction
    products: List[Product] = []
    msg, status, result = __append_bought_ids_to_product_list(products, bought_ids, now, room)
    if status == 400:
        return render(request, 'stregsystem/error_productdoesntexist.html', {'failedProduct': result, 'room': room})

    order = Order.from_products(member=member, products=products, room=room)

    msg, status, result = __execute_order(order)
    if 'Out of stock' in msg:
        return render(request, 'stregsystem/error_stregforbud.html', locals())
    elif 'Stregforbud' in msg:
        return render(request, 'stregsystem/error_stregforbud.html', locals(), status=402)

    (
        promille,
        is_ballmer_peaking,
        bp_minutes,
        bp_seconds,
        caffeine,
        cups,
        product_contains_caffeine,
        is_coffee_master,
        cost,
        give_multibuy_hint,
        sale_hints,
        member_has_low_balance,
        member_balance,
    ) = __set_local_values(member, room, products, order, now)

    products_with_counts = Counter([product for product in products]).most_common()

    # THIS WAS NOT IN THE ORIGINAL STREGSYSTEM AND I ADDED IT BECAUSE OTHERWISE IT WOULD
    # NOT SHOW THE PRODUCTS AFTER USING QUICKBUY
    ProductNotePair = namedtuple('ProductNotePair', 'product note')
    product_note_pair_list = [
        ProductNotePair(product, __get_active_notes_for_product(product)) for product in __get_productlist(room.id)
    ]

    return render(request, 'stregsystem/index_sale.html', locals())


def usermenu(request, room, member, bought, from_sale=False):
    negative_balance = member.balance < 0
    product_list = __get_productlist(room.id)
    ProductNotePair = namedtuple('ProductNotePair', 'product note')
    product_note_pair_list = [
        ProductNotePair(product, __get_active_notes_for_product(product)) for product in __get_productlist(room.id)
    ]
    news = __get_news()
    promille = member.calculate_alcohol_promille()
    (
        is_ballmer_peaking,
        bp_minutes,
        bp_seconds,
    ) = ballmer_peak(promille)

    caffeine = member.calculate_caffeine_in_body()
    cups = caffeine_mg_to_coffee_cups(caffeine)
    is_coffee_master = member.is_leading_coffee_addict()

    give_multibuy_hint, sale_hints = _multibuy_hint(timezone.now(), member)
    give_multibuy_hint = give_multibuy_hint and from_sale

    heatmap_context = prepare_heatmap_template_context(member, 12, datetime.date.today())

    products_with_counts = Counter([product for product in product_list]).most_common()

    if member.has_stregforbud():
        return render(request, 'stregsystem/error_stregforbud.html', locals())
    else:
        return render(request, 'stregsystem/menu.html', {**locals(), **heatmap_context})


def menu_userinfo(request, room_id, member_id):
    room = Room.objects.get(pk=room_id)
    news = __get_news()
    member = Member.objects.get(pk=member_id, active=True)

    if not member.signup_due_paid:
        return render(request, 'stregsystem/error_signupdue.html', locals())

    if not member.signup_approved():
        return render(request, 'stregsystem/error_signup_not_approved.html', locals())

    stats = Sale.objects.filter(member_id=member_id).aggregate(
        total_amount=Sum('price'), total_purchases=Count('timestamp')
    )

    all_sales = member.sale_set.order_by('-timestamp')
    paginator = Paginator(all_sales, 10)
    list_number = request.GET.get('purchaselist', 1)
    last_sale_list = paginator.get_page(list_number)

    last_payment = member.get_last_payment()

    negative_balance = member.balance < 0
    stregforbud = member.has_stregforbud()

    return render(request, 'stregsystem/menu_userinfo.html', locals())


def send_userdata(request, room_id, member_id):
    from .mail import send_userdata_mail, data_sent

    room = Room.objects.get(pk=room_id)
    member = Member.objects.get(pk=member_id, active=True)

    if not member.signup_due_paid:
        return render(request, 'stregsystem/error_signupdue.html', locals())

    if not member.signup_approved():
        return render(request, 'stregsystem/error_signup_not_approved.html', locals())

    mail_sent = send_userdata_mail(member)
    sent_time = data_sent[member.id]
    current_time = timezone.now()
    td = current_time - sent_time
    minutes = 5 - ((td.seconds % 3600) // 60)

    return render(request, "stregsystem/sent_userdata.html", locals())


def menu_userpay(request, room_id, member_id):
    room = Room.objects.get(pk=room_id)
    member = Member.objects.get(pk=member_id, active=True)

    if not member.signup_due_paid:
        return render(request, 'stregsystem/error_signupdue.html', locals())

    if not member.signup_approved():
        return render(request, 'stregsystem/error_signup_not_approved.html', locals())

    amounts = {100, 200}

    last_payment = member.get_last_payment()
    if last_payment:
        amounts.add(last_payment.amount / 100.0)

    negative_balance = member.balance < 0
    if negative_balance:
        amounts.add(-member.balance / 100.0)

    amounts = sorted(amounts)

    return render(request, 'stregsystem/menu_userpay.html', locals())


def menu_userrank(request, room_id, member_id):
    from_date = fjule_party(datetime.datetime.today().year - 1)
    to_date = datetime.datetime.now(tz=pytz.timezone("Europe/Copenhagen"))
    room = Room.objects.get(pk=room_id)
    member = Member.objects.get(pk=member_id, active=True)

    if not member.signup_due_paid:
        return render(request, 'stregsystem/error_signupdue.html', locals())

    if not member.signup_approved():
        return render(request, 'stregsystem/error_signup_not_approved.html', locals())

    def ranking(category_ids, from_d, to_d):
        qs = (
            Member.objects.filter(sale__product__in=category_ids, sale__timestamp__gt=from_d, sale__timestamp__lte=to_d)
            .annotate(Count('sale'))
            .order_by('-sale__count', 'username')
        )
        if member not in qs:
            return 0, qs.count()
        return list(qs).index(Member.objects.get(id=member.id)) + 1, int(qs.count())

    def get_product_ids_for_category(category) -> list:
        return list(
            Product.objects.filter(categories__exact=Category.objects.get(name__exact=category)).values_list(
                'id', flat=True
            )
        )

    def category_per_uni_day(category_ids, from_d, to_d):
        qs = Member.objects.filter(
            id=member.id,
            sale__product__in=category_ids,
            sale__timestamp__gt=from_d,
            sale__timestamp__lte=to_d,
        )
        if member not in qs:
            return 0
        else:
            return "{:.2f}".format(qs.count() / ((to_d - from_d).days * 162.14 / 365))  # university workdays in 2021

    def sale_count_for_product(category_ids, from_d, to_d):
        qs = Sale.objects.filter(
            member=member,
            product__in=category_ids,
            timestamp__gt=from_d,
            timestamp__lte=to_d,
        )
        return qs.count()

    # let user know when they first purchased a product
    member_first_purchase = "Ikke endnu, køb en limfjordsporter!"
    first_purchase = Sale.objects.filter(member=member_id).order_by('-timestamp')
    if first_purchase.exists():
        member_first_purchase = first_purchase.last().timestamp

    form = RankingDateForm()
    if request.method == "POST" and request.POST['custom-range']:
        form = RankingDateForm(request.POST)
        if form.is_valid():
            from_date = form.cleaned_data['from_date']
            to_date = form.cleaned_data['to_date'] + datetime.timedelta(days=1)
    else:
        # setup initial dates for form and results
        form = RankingDateForm(initial={'from_date': from_date, 'to_date': to_date})

    # get prod_ids for each category as dict {cat: [key1, key2])}, then flatten list of singleton
    # dicts into one dict, lastly calculate member_id rating and units/weekday for category_ids
    rankings = {
        key: (
            ranking(category_ids, from_date, to_date),
            category_per_uni_day(category_ids, from_date, to_date),
            sale_count_for_product(category_ids, from_date, to_date),
        )
        for key, category_ids in {
            k: v
            for x in map(lambda x: {x: get_product_ids_for_category(x)}, list(Category.objects.all()))
            for k, v in x.items()
        }.items()
    }

    return render(request, 'stregsystem/menu_userrank.html', locals())


def menu_sale(request, room_id, member_id, product_id=None):
    room = Room.objects.get(pk=room_id)
    news = __get_news()
    member = Member.objects.get(pk=member_id, active=True)

    if not member.signup_due_paid:
        return render(request, 'stregsystem/error_signupdue.html', locals())

    if not member.signup_approved():
        return render(request, 'stregsystem/error_signup_not_approved.html', locals())

    product = None
    if request.method == 'POST':
        purchase = PurchaseForm(request.POST)
        if not purchase.is_valid():
            return HttpResponseBadRequest(
                "Cannot complete sale, get help at /dev/null or at mailto:[treo|fit]@fklub.dk"
            )

        try:
            product = Product.objects.get(
                Q(pk=purchase.cleaned_data['product_id']),
                Q(active=True),
                Q(rooms__id=room_id) | Q(rooms=None),
                Q(deactivate_date__gte=timezone.now()) | Q(deactivate_date__isnull=True),
            )

            order = Order.from_products(member=member, room=room, products=(product,))

            order.execute()

        except Product.DoesNotExist:
            pass
        except StregForbudError:
            return render(request, 'stregsystem/error_stregforbud.html', locals())
        except NoMoreInventoryError:
            # @INCOMPLETE this should render with a different template
            return render(request, 'stregsystem/error_stregforbud.html', locals())

    # Refresh member, to get new amount
    member = Member.objects.get(pk=member_id, active=True)
    return usermenu(request, room, member, product, from_sale=True)


@login_required(login_url='/ffo/login')  # named URL or a path
def intent_confirmation(request, intent_id):
    member = get_object_or_404(Member, paired_user=request.user)
    intent = get_object_or_404(Intent, id=intent_id)

    buystring = member.username + " " + intent.product_string
    username, bought_ids = parser.parse(_pre_process(buystring))

    counts = Counter(bought_ids)
    products = Product.objects.in_bulk(counts.keys())

    lines = [
        {"name": p.name, "qty": counts[i], "price": p.price, "total": p.price * counts[i]} for i, p in products.items()
    ]

    checkout_total = sum(line["total"] for line in lines)

    expires_at = datetime.datetime.now() + datetime.timedelta(hours=1)

    after_purchase_balance = member.balance - checkout_total
    has_funds = after_purchase_balance > 0

    suggested_topup = 0

    if after_purchase_balance < 0:  # Not enough
        suggested_topup = max(MINIMUM_TOPUP_AMOUNT, abs(after_purchase_balance))
        messages.warning(request, "Du har ikke nok stregdollars på din stregkonto")
    elif after_purchase_balance < LOW_BALANCE_THRESHOLD:  # Low amount after purchase - suggest top-up
        suggested_topup = MINIMUM_TOPUP_AMOUNT

        # Suggest last paid amount
        last_payment = member.get_last_payment()
        if last_payment:
            suggested_topup = last_payment.amount

        messages.info(request, "Du har ikke så mange stregdollars tilbage")

    return render(request, "modal/pay_confirm.html", locals())


def _redirect_to_intent_origin(request, intent, status: str):
    """Append ?payment_status=<status> to the intent's return_url."""
    if intent.return_url:
        parsed = urlparse(intent.return_url)
        # Preserve any existing query params the webshop may have included
        params = parse_qs(parsed.query)
        params["payment_status"] = [status]
        new_query = urlencode(params, doseq=True)
        return redirect(urlunparse(parsed._replace(query=new_query)))

        # Popup mode: no return_url, talk to opener via postMessage then self-close
    return render(request, "modal/pay_done.html", {"status": status})


@login_required(login_url='/ffo/login')
@require_POST
def intent_accept(request, intent_id):
    member = get_object_or_404(Member, paired_user=request.user)
    intent = get_object_or_404(Intent, id=intent_id, status=Intent.INITIATED)

    if intent.check_intent_expired():
        messages.error(request, "Betalingsanmodningen er udløbet.")
        return _redirect_to_intent_origin(request, intent, status="expired")

    # Store accepting member as intent owner
    intent.member = member
    intent.status = Intent.PENDING

    # Execute the actual purchase the same way the rest of stregsystem does
    # NOTE: The buy string is valid at this point.
    try:
        status = intent.finalize_intent()
    except Product.DoesNotExist:
        intent.status = Intent.CANCELLED
        messages.error(request, "Produktet findes ikke længere.")
        return _redirect_to_intent_origin(request, intent, status="fail")
    except NoMoreInventoryError:
        intent.status = Intent.CANCELLED
        messages.error(request, "Varen er desværre udsolgt.")
        return _redirect_to_intent_origin(request, intent, status="fail")

    # The only two states which should give a success
    if not status in [Intent.FINALIZED, Intent.PENDING]:
        return _redirect_to_intent_origin(request, intent, status="fail")

    # webhook call is triggered on save
    intent.save()
    return _redirect_to_intent_origin(request, intent, status="success")


@login_required(login_url='/ffo/login')
def intent_cancel(request, intent_id):
    member = get_object_or_404(Member, paired_user=request.user)
    intent = get_object_or_404(Intent, id=intent_id, status=Intent.INITIATED)

    if intent.check_intent_expired():
        messages.error(request, "Betalingsanmodningen er udløbet.")
        return _redirect_to_intent_origin(request, intent, status="expired")

    # Store cancelling member as intent owner
    intent.member = member
    intent.status = Intent.ABORTED

    # webhook call is triggered on save
    intent.save()

    return _redirect_to_intent_origin(request, intent, status="cancelled")


@staff_member_required()
@permission_required("stregsystem.import_batch_payments")
def batch_payment(request):
    PaymentFormSet = forms.modelformset_factory(
        Payment, fields=("member", "amount"), widgets={"member": forms.Select(attrs={"class": "select2"})}
    )
    if request.method == "POST":
        formset = PaymentFormSet(request.POST, request.FILES)
        if formset.is_valid():
            # @HACK For some reason django formsets get different member
            # instances with the same values instead of the same instance. This
            # means that if we update the member balance and save it, then
            # repeat, the second write will overwrite the first. In case you
            # don't know, that's not good.
            # To work around this we have to set all the member instances to be
            # the same if they have the same id. This is very, although
            # slightly less, bad - Jesper Jensen 16/02-2017
            payments = formset.save(commit=False)

            # @HACK: We need to consolidate all the member so they are the same
            # instances. We do this by just saving the first one and setting
            # all the remaining with the same id to be that instance aswell.
            members = {}
            for payment in payments:
                if payment.member.id not in members:
                    members[payment.member.id] = payment.member
                payment.member = members[payment.member.id]

            for payment in payments:
                payment.save()

            return render(request, "admin/stregsystem/batch_payment_done.html", {})
    else:
        formset = PaymentFormSet(queryset=Payment.objects.none())
    return render(
        request,
        "admin/stregsystem/batch_payment.html",
        {
            "formset": formset,
            "select2_js": settings.SELECT2_JS,
            "select2_css": settings.SELECT2_CSS,
        },
    )


@staff_member_required()
@permission_required("stregsystem.admin_onboarding", login_url="/admin/login/")
def admin_onboarding(request):
    if request.method == "GET" and request.GET.get("member"):
        return _member_onboarding_status(
            request.GET["member"], request.GET.get("username", ""), request.GET.get("reset") == "1"
        )

    MemberFormSet = forms.formset_factory(AdminOnboardingMemberForm, extra=1, can_delete=True)
    options_form = AdminOnboardingOptionsForm(request.POST or None)
    formset = MemberFormSet(request.POST or None)
    results = request.session.pop("admin_onboarding_results", None)

    if request.method == "POST" and options_form.is_valid() and formset.is_valid():
        planned = _plan_onboarding(formset, options_form)
        if planned:
            try:
                _run_onboarding(planned, request)
            except DatabaseError:
                options_form.add_error(None, "Ingen ændringer blev gemt. Prøv igen.")
            else:
                return redirect("admin_onboarding")

    return render(
        request,
        "admin/stregsystem/admin_onboarding.html",
        {
            "options_form": options_form,
            "formset": formset,
            "results": results,
        },
    )


def _plan_onboarding(formset, options_form):
    """Decide per row whether it links an existing user or creates/renames a companion user, or
    put the problem on the row it belongs to. An empty list means nothing may be written."""
    shared_groups = list(options_form.cleaned_data["groups"])
    planned = []
    seen = {}
    members_seen = set()
    rows = 0
    ok = True

    for form in formset.forms:
        member = form.cleaned_data.get("member")
        if not member or form.cleaned_data.get("DELETE"):
            continue
        rows += 1
        if member.pk in members_seen:
            form.add_error("member", "Medlemmet står på flere rækker")
            ok = False
            continue
        members_seen.add(member.pk)
        username = form.cleaned_data["username"].strip() or _suggested_username(member)
        try:
            UnicodeUsernameValidator()(username)
        except ValidationError:
            form.add_error("username", f"Ugyldigt brugernavn: {username}")
            ok = False
            continue
        # MySQL compares usernames case-insensitively, so "Same" and "same" collide there
        key = username.casefold()
        if key in seen:
            form.add_error("username", f"Brugernavnet {username} bruges også på en anden række")
            seen[key].add_error("username", f"Brugernavnet {username} bruges også på en anden række")
            ok = False
            continue
        seen[key] = form
        # A name that is already an auth user is the account this member should be linked to,
        # not a collision; only another member's user is off limits.
        target = User.objects.filter(username__iexact=username).exclude(pk=member.paired_user_id or 0).first()
        if target and Member.objects.filter(paired_user=target).exclude(pk=member.pk).exists():
            form.add_error("username", f"Brugernavnet {username} tilhører et andet medlem")
            ok = False
            continue
        user = target or member.paired_user
        reset_password = form.cleaned_data["reset_password"]
        # The address is only needed when a password is about to be mailed
        if (reset_password or user is None or not user.password) and not member.email:
            form.add_error("member", "Medlemmet mangler en mailadresse")
            ok = False
            continue
        planned.append(
            {
                "member": member,
                "username": username,
                "target": target,
                "groups": list(dict.fromkeys(shared_groups + list(form.cleaned_data["groups"]))),
                "reset_password": reset_password,
            }
        )

    if not rows:
        options_form.add_error(None, "Vælg mindst ét medlem.")
    return planned if ok else []


def _run_onboarding(planned, request):
    """All writes commit together; the mails leave only once they are on disk."""
    with transaction.atomic():
        outcomes = [_onboard_admin(plan, request) for plan in planned]

    results = []
    for plan, outcome in zip(planned, outcomes):
        member = plan["member"]
        mail = "kept"
        if outcome["password"]:
            sent = send_admin_onboarding_mail(member, outcome["user"], outcome["password"], outcome["groups"])
            mail = "sent" if sent else "failed"
        results.append(
            {
                "member_username": member.username,
                "email": member.email,
                "username": outcome["user"].username,
                "previous_username": outcome["previous_username"],
                "removed_user": outcome["removed_user"],
                "kept_user": outcome["kept_user"],
                "linked": outcome["linked"],
                "groups": outcome["groups"],
                "mail": mail,
            }
        )
    request.session["admin_onboarding_results"] = results


def _is_autogenerated_username(member, user):
    return bool(re.fullmatch(rf"auth_{member.pk}(_\d+)?", user.username))


def _suggested_username(member):
    """The username the tool writes when the row's username field is left empty."""
    user = member.paired_user
    if user and not _is_autogenerated_username(member, user):
        return user.username
    return member.username


def _member_onboarding_status(member_id, typed_username="", reset=False):
    if not member_id.isdigit():
        raise Http404
    member = get_object_or_404(Member, pk=member_id)
    suggested = _suggested_username(member)
    username = typed_username.strip() or suggested
    return JsonResponse(
        {
            "member_username": member.username,
            "suggested_username": suggested,
            "outcome": _onboarding_outcome(member, username, reset),
            "candidates": _onboarding_candidates(member) if member.paired_user is None else [],
        }
    )


def _onboarding_outcome(member, username, reset=False):
    """The one sentence the row shows: what Onboard will do with this member and username."""
    user = member.paired_user
    target = User.objects.filter(username__iexact=username).exclude(pk=member.paired_user_id or 0).first()
    owner = Member.objects.filter(paired_user=target).exclude(pk=member.pk).first() if target else None
    if owner:
        return f"{username} tilhører {owner.username}"
    if target:
        parts = [f"Linker til eksisterende bruger {target.username}"]
        if user is not None:
            kept = "beholdes" if not _is_autogenerated_username(member, user) else "slettes"
            parts.append(f"{user.username} {kept}")
        current = target
    else:
        current = user
        if user is None:
            parts = [f"Opretter ny bruger {username}"]
        elif user.username == username:
            parts = [f"Opdaterer bruger {username}"]
        else:
            parts = [f"Omdøber {user.username} til {username}"]
    if current is None or not current.password:
        parts.append("adgangskode sendes på mail")
    elif reset:
        parts.append("ny adgangskode sendes på mail")
    return " · ".join(parts)


def _onboarding_candidates(member):
    """Unlinked accounts that look like they belong to this member, so a legacy admin whose
    username no longer matches the member's can be found without leaving the page."""
    query = None
    if member.email:
        query = Q(email__iexact=member.email)
    if member.firstname and member.lastname:
        name_query = Q(first_name__iexact=member.firstname, last_name__iexact=member.lastname)
        query = name_query if query is None else query | name_query
    if query is None:
        return []
    unlinked = User.objects.exclude(pk__in=Member.objects.exclude(paired_user=None).values_list("paired_user_id"))
    return list(unlinked.filter(query).values_list("username", flat=True)[:3])


def _onboard_admin(plan, request):
    member = plan["member"]
    target = plan["target"]
    previous_username = None
    removed_user = None
    kept_user = None

    if target is None:
        if member.paired_user_id is None:
            member.generate_companion_user()
        user = member.paired_user
        if user.username != plan["username"]:
            if not _is_autogenerated_username(member, user):
                previous_username = user.username
            user.username = plan["username"]
        linked = False
    else:
        user = target
        previous = member.paired_user
        if previous is not None and previous.pk != user.pk:
            # Re-linking means the autogenerated auth_<id> user it replaces can go; a user
            # somebody created on purpose is left alone so its history stays
            if _is_autogenerated_username(member, previous):
                removed_user = previous.username
            else:
                kept_user = previous.username
            member.paired_user = user
            member.save()
            if removed_user:
                previous.delete()
        elif previous is None:
            member.paired_user = user
            member.save()
        linked = True

    user.email = member.email or user.email
    user.is_staff = True
    user.is_active = True
    password = None
    # A companion user is created with an empty password, a real account keeps its own
    if not user.password or plan["reset_password"]:
        password = get_random_string(16)
        user.set_password(password)
    user.save()
    user.groups.add(*plan["groups"])
    groups = sorted(user.groups.values_list("name", flat=True))

    details = []
    if previous_username:
        details.append(f"renamed from {previous_username} to {plan['username']}")
    if linked:
        details.append("linked to existing user")
    if removed_user:
        details.append(f"removed {removed_user}")
    if kept_user:
        details.append(f"kept {kept_user}")
    details.append("new password generated" if password else "kept existing password")
    LogEntry.objects.log_action(
        user_id=request.user.pk,
        content_type_id=ContentType.objects.get_for_model(Member).pk,
        object_id=member.pk,
        object_repr=str(member),
        action_flag=CHANGE,
        change_message="Admin onboarding: "
        + ", ".join(group.name for group in plan["groups"])
        + "; "
        + "; ".join(details),
    )

    return {
        "user": user,
        "groups": groups,
        "previous_username": previous_username,
        "removed_user": removed_user,
        "kept_user": kept_user,
        "linked": linked,
        "password": password,
    }


def approval_tool_context(request, approval_formset_factory, approval_queryset, approval_model: Type[ApprovalModel]):
    data = dict()

    if request.method == "GET":
        data['formset'] = approval_formset_factory(queryset=approval_queryset)
    elif request.method == "POST" and request.POST['action'] == "Submit pre-matched entries":
        count = submit_filled_mobilepayments(request.user)

        data['submitted_count'] = count
        data['formset'] = approval_formset_factory(queryset=approval_queryset)
    elif request.method == "POST" and request.POST['action'] == "Submit":
        form = approval_formset_factory(request.POST)

        if form.is_valid():
            try:
                # Do custom validation on form to avoid race conditions with autopayment
                count = approval_model.process_submitted(form.cleaned_data, request.user)
                data['submitted_count'] = count
            except PaymentToolException as e:
                data['error_count'] = e.inconsistent_mbpayments_count
                data['error_transaction_ids'] = e.inconsistent_transaction_ids

            # refresh form after submission
            data['formset'] = approval_formset_factory(queryset=approval_queryset)
        else:
            # update form with errors
            data['formset'] = form
    elif request.method == "POST" and request.POST['action'] == "Import via MobilePay API":
        before_count = MobilePayment.objects.count()
        management.call_command('importmobilepaypayments')
        count = MobilePayment.objects.count() - before_count

        data['api'] = f"Successfully imported {count} MobilePay transactions"
        data['formset'] = approval_formset_factory(queryset=approval_queryset)
    else:
        data['formset'] = approval_formset_factory(queryset=approval_queryset)

    return data


@staff_member_required()
@permission_required("stregsystem.mobilepaytool_access")
def payment_tool(request):
    paytool_form_set = modelformset_factory(MobilePayment, form=PaymentToolForm, extra=0)

    data = approval_tool_context(request, paytool_form_set, make_unprocessed_mobilepayment_query(), MobilePayment)

    if bool(data):
        pass
    elif request.method == "POST" and 'csv_file' in request.FILES and request.POST['action'] == "Import MobilePay CSV":
        # Prepare uploaded CSV to be read
        csv_file = request.FILES['csv_file']
        csv_file.seek(0)

        data['imports'], data['duplicates'] = parse_csv_and_create_mobile_payments(
            str(csv_file.read().decode('utf-8')).splitlines()
        )

        # refresh form after submission
        data['formset'] = paytool_form_set(queryset=make_unprocessed_mobilepayment_query())

    return render(request, "admin/stregsystem/approval_tools/payment_tool.html", data)


@staff_member_required()
@permission_required("stregsystem.signuptool_access")
def signup_tool(request):
    signuptool_form_set = modelformset_factory(PendingSignup, form=SignupToolForm, extra=0)

    data = approval_tool_context(request, signuptool_form_set, make_unprocessed_signups_query(), PendingSignup)

    if bool(data):
        pass
    elif request.method == "POST" and request.POST['action'] == "Process transactions for sign-ups":
        # TODO: Make changes here
        # management.call_command('autosignup')
        data['formset'] = signuptool_form_set(queryset=make_unprocessed_signups_query())

    return render(request, "admin/stregsystem/approval_tools/signup_tool.html", data)


# API views


def get_payment_qr(request):
    form = QRPaymentForm(request.GET)
    if not form.is_valid():
        return HttpResponseBadRequest("Invalid input for MobilePay QR code generation")

    username = form.cleaned_data.get('username')
    amount = form.cleaned_data.get('amount')

    return qr_code(mobilepay_launch_uri(username, amount))


def perform_signup(validated_form: SignupForm) -> PendingSignup:
    if not validated_form.is_valid():
        raise ValidationError("The provided form contains errors: %s" % validated_form.errors)

    username: str = validated_form.cleaned_data['username']

    if Member.objects.filter(username__iexact=username).exists():
        raise ValidationError("Username already taken")

    member = Member.objects.create(
        username=validated_form.cleaned_data.get('username'),
        firstname=validated_form.cleaned_data.get('firstname'),
        lastname=validated_form.cleaned_data.get('lastname'),
        email=validated_form.cleaned_data.get('email'),
        notes=validated_form.cleaned_data.get('notes'),
        gender=validated_form.cleaned_data.get('gender'),
        signup_due_paid=False,
    )
    signup_request = PendingSignup(member=member, due=200 * 100)
    signup_request.save()

    return signup_request


def signup(request):
    is_post = request.method == "POST"
    form = SignupForm(request.POST) if is_post else SignupForm()

    if is_post and form.is_valid():
        if Member.objects.filter(username=form.cleaned_data.get('username')).all().count() > 0:
            form.add_error("username", "Brugernavn allerede i brug")
            return render(request, "stregsystem/signup.html", locals())

        pending_signup = perform_signup(form)

        return redirect('signup_status', signup_id=pending_signup.id)

    return render(request, "stregsystem/signup.html", locals())


def signup_status(request, signup_id):
    try:
        pending_signup = PendingSignup.objects.get(pk=signup_id)
    except PendingSignup.DoesNotExist:
        return redirect('signup')

    mobilepay_url = pending_signup.generate_mobilepay_url()

    qr = io.BytesIO()
    qrcode.make(mobilepay_url, image_factory=qrcode.image.svg.SvgPathFillImage).save(qr)

    mobilepay_qr_svg = qr.getvalue().decode('utf-8').splitlines()[1]
    qr.close()

    return render(request, "stregsystem/signup_status.html", locals())


def get_active_items(request):
    room_id = request.GET.get('room_id') or None

    if room_id is None:
        return HttpResponseBadRequest("Parameter missing: room_id")
    elif not room_id.isdigit():
        return HttpResponseBadRequest("Parameter invalid: room_id")

    try:
        room = Room.objects.get(pk=room_id)
    except Room.DoesNotExist:
        return HttpResponseBadRequest("Room not found")

    # TODO: Check whether room exists
    items = __get_productlist(room_id)
    items_dict = {item.id: {'name': item.name, 'price': item.price} for item in items}
    return JsonResponse(items_dict, json_dumps_params={'ensure_ascii': False})


def get_member_active(request):
    member_id = request.GET.get('member_id') or None
    if member_id is None:
        return HttpResponseBadRequest("Parameter missing: member_id")
    elif not member_id.isdigit():
        return HttpResponseBadRequest("Parameter invalid: member_id")

    try:
        member = Member.objects.get(pk=member_id)
    except Member.DoesNotExist:
        return HttpResponseBadRequest("Member not found")

    return JsonResponse({'active': member.active})


def get_member_id(request):
    username = request.GET.get('username') or None
    if username is None:
        return HttpResponseBadRequest("Parameter missing: username")

    try:
        member = Member.objects.get(username__iexact=username, active=True)
    except Member.DoesNotExist:
        return HttpResponseBadRequest("Member not found")

    return JsonResponse({'member_id': member.pk})


def get_product_category_mappings(request):
    return JsonResponse(
        {
            p.pk: [{'category_id': cat.pk, 'category_name': cat.name} for cat in p.categories.all()]
            for p in Product.objects.all()
        }
    )


def get_member_sales(request):
    member_id = request.GET.get('member_id') or None
    if member_id is None:
        return HttpResponseBadRequest("Parameter missing: member_id")
    elif not member_id.isdigit():
        return HttpResponseBadRequest("Parameter invalid: member_id")

    try:
        member = Member.objects.get(pk=member_id)
    except Member.DoesNotExist:
        return HttpResponseBadRequest("Member not found")

    count = 10 if request.GET.get('count') is None else int(request.GET.get('count') or 10)
    sales = Sale.objects.filter(member=member).order_by('-timestamp')[:count]
    return JsonResponse(
        {'sales': [{'timestamp': s.timestamp, 'product': s.product.name, 'price': s.product.price} for s in sales]}
    )


def get_member_balance(request):
    member_id = request.GET.get('member_id') or None
    if member_id is None:
        return HttpResponseBadRequest("Parameter missing: member_id")
    elif not member_id.isdigit():
        return HttpResponseBadRequest("Parameter invalid: member_id")

    try:
        member = Member.objects.get(pk=member_id)
    except Member.DoesNotExist:
        return HttpResponseBadRequest("Member not found")

    return JsonResponse({'balance': member.balance})


def get_member_info(request):
    member_id = str(request.GET.get('member_id')) or None
    if member_id is None:
        return HttpResponseBadRequest("Parameter missing: member_id")
    elif not member_id.isdigit():
        return HttpResponseBadRequest("Parameter invalid: member_id")

    try:
        member = Member.objects.get(pk=member_id)
    except Member.DoesNotExist:
        return HttpResponseBadRequest("Member not found")

    return JsonResponse(
        {
            'balance': member.balance,
            'username': member.username,
            'active': member.active,
            'name': f'{member.firstname} {member.lastname}',
            'signup_due_paid': member.signup_due_paid,
        }
    )


def find_user_from_id(user_id: int):
    try:
        return Member.objects.get(pk=user_id)
    except Member.DoesNotExist:
        return None


def get_named_products(request):
    items = NamedProduct.objects.all()
    items_dict = {item.name: item.product.id for item in items}
    return JsonResponse(items_dict, json_dumps_params={'ensure_ascii': False})


def get_signup_status(request):
    username = request.GET.get('username') or None
    if username is None:
        return HttpResponseBadRequest("Parameter missing: username")

    try:
        member = Member.objects.get(username=username)
    except Member.DoesNotExist:
        return HttpResponseBadRequest("Member not found")

    try:
        pending_signup = PendingSignup.objects.get(member=member)
        return JsonResponse({'due': pending_signup.due, 'status': pending_signup.status})
    except PendingSignup.DoesNotExist:
        # Member exists but no signup object does, assume it was approved.
        return JsonResponse({'due': 0, 'status': ApprovalModel.APPROVED})


@csrf_exempt
def post_signup(request):
    if request.method != "POST":
        return HttpResponseBadRequest()
    else:
        try:
            data = json.loads(request.body)
        except json.JSONDecodeError:
            return HttpResponseBadRequest("Invalid JSON payload.")

        # Convert 'education' to proper field 'notes'
        try:
            data['notes'] = data.pop('education')
        except KeyError:
            return HttpResponseBadRequest('Parameter invalid: education')

        signup_form = SignupForm(data)

        if not signup_form.is_valid():
            return HttpResponseBadRequest(f"Parameter invalid: {', '.join(signup_form.errors.keys())}")

        try:
            pending_signup = perform_signup(signup_form)
        except ValidationError as err:
            return HttpResponseBadRequest(err.message)

        msg, status, ret_obj = (
            "OK",
            200,
            {
                'due': pending_signup.due,
                'username': pending_signup.member.username,
            },
        )

        return JsonResponse(
            {'status': status, 'msg': msg, 'values': ret_obj}, json_dumps_params={'ensure_ascii': False}
        )


@csrf_exempt
def api_sale(request):
    if request.method != "POST":
        return HttpResponseBadRequest()
    else:
        data = json.loads(request.body)
        buy_string = str(data['buystring']).strip()
        room = str(data['room']) or None
        member_id = str(data['member_id']) or None

        if room is None:
            return HttpResponseBadRequest("Parameter missing: room")
        if not room.isdigit():
            return HttpResponseBadRequest("Parameter invalid: room")
        if buy_string is None:
            return HttpResponseBadRequest("Parameter missing: buystring")
        if member_id is None:
            return HttpResponseBadRequest("Parameter missing: member_id")
        if not member_id.isdigit():
            return HttpResponseBadRequest("Parameter invalid: member_id")

        try:
            username, bought_ids = parser.parse(_pre_process(buy_string))
        except parser.ParseError as e:
            return HttpResponseBadRequest("Parse error: {}".format(e))

        try:
            member = Member.objects.get(pk=member_id)
        except Member.DoesNotExist:
            return HttpResponseBadRequest("Member not found")

        if not member.signup_due_paid:
            return HttpResponseBadRequest("Signup due not paid")

        if not member.signup_approved():
            return HttpResponseBadRequest("Signup not manually approved")

        if username.casefold() != member.username.casefold():
            return HttpResponseBadRequest("Username does not match member_id")

        if not buy_string.startswith(member.username):
            buy_string = f'{member.username} {buy_string}'

        try:
            room = Room.objects.get(pk=room)
        except Room.DoesNotExist:
            return HttpResponseBadRequest("Parameter invalid: room")
        msg, status, ret_obj = api_quicksale(request, room, member, bought_ids)
        return JsonResponse(
            {'status': status, 'msg': msg, 'values': ret_obj}, json_dumps_params={'ensure_ascii': False}
        )


@csrf_exempt
def api_sale_intent(request):
    if request.method != "POST":
        return HttpResponseBadRequest()

    data = json.loads(request.body)

    # Parse productstring parameter
    product_string = str(data.get('productstring', '')).strip() or None

    if product_string is None:
        return HttpResponseBadRequest("Parameter missing: productstring")

    _validate_buystring(product_string)

    # Parse room_id parameter
    room_id = None
    if 'room_id' in data:
        room_id = str(data['room_id']) or None

    if room_id is None:
        return HttpResponseBadRequest("Parameter missing: room_id")
    if not room_id.isdigit():
        return HttpResponseBadRequest("Parameter invalid: room_id")

    try:
        room = Room.objects.get(pk=room_id)
    except Room.DoesNotExist:
        return HttpResponseBadRequest("Room not found")

    # Parse webhook_url parameter
    webhook_url = None
    if 'webhook_url' in data:
        webhook_url = str(data['webhook_url']).strip() or None

    if webhook_url == "":
        webhook_url = None

    # Parse return_url parameter
    return_url = None
    if 'return_url' in data:
        return_url = str(data['return_url']).strip() or None

    if return_url == "":
        return_url = None

    # Parse max_expires_in_seconds parameter
    max_expires_in_seconds = int(data['max_expires_in_seconds']) or -1

    if max_expires_in_seconds == -1:
        intent_life_span = datetime.timedelta(seconds=600)
    else:
        intent_life_span = datetime.timedelta(seconds=min(max_expires_in_seconds, 600))

    intent = _create_intent(product_string, room, webhook_url, return_url, datetime.datetime.now() + intent_life_span)
    response = {
        "id": intent.id,
        "secret": intent.secret,
        "status": intent.status,
        "confirmation_url": _get_confirmation_url(request, intent.id),
        "expires_at": intent.expires_at,
        "productstring": product_string,
        "room_id": room_id,
    }
    return JsonResponse(response, json_dumps_params={'ensure_ascii': False}, status=201)


def _get_confirmation_url(request, intent_id) -> str:
    return request.build_absolute_uri(reverse("pay_intent", kwargs={"intent_id": intent_id}))


def _validate_buystring(buy_string) -> bool:
    try:
        _, _ = parser.parse(_pre_process("dummy " + buy_string))
        return True
    except parser.QuickBuyError:
        return False


def _create_intent(product_string, room, webhook_url, return_url, expires_at):
    return Intent.objects.create(
        webhook_url=webhook_url,
        return_url=return_url,
        room=room,
        expires_at=expires_at,
        product_string=product_string,
    )


def api_sale_intent_detailed_status(request, intent_id):
    intent = get_object_or_404(Intent, id=intent_id)

    details = {}
    if intent.status == Intent.INITIATED:
        pass
    elif intent.status == Intent.PENDING:
        pass
    elif intent.status == Intent.ABORTED:
        pass
    elif intent.status == Intent.FINALIZED:
        order = Order.from_buystring(intent.buy_string, intent.room, intent.created_at)
        details = __sale_details_as_dict(
            intent.member, intent.room, order.get_products(), order, order.created_on, order.get_bought_ids()
        )
    elif intent.status == Intent.CANCELLED:
        raise Http404
    elif intent.status == Intent.EXPIRED:
        pass
    else:
        raise NotImplementedError

    return JsonResponse(
        {
            "id": intent.id,
            "status": intent.status,  # or similar. But not "deleted", that will return 404
            "expires_at": intent.expires_at,
            "updated_at": intent.updated_at,
            "details": details,
        },
        json_dumps_params={'ensure_ascii': False},
    )


def api_quicksale(request, room, member: Member, bought_ids):
    now = timezone.now()

    # Retrieve products and construct transaction
    products: List[Product] = []

    msg, status, result = __append_bought_ids_to_product_list(products, bought_ids, now, room)
    if status == 400:
        return msg, status, result

    order = Order.from_products(member=member, products=products, room=room)

    msg, status, result = __execute_order(order)
    if status != 200:
        return msg, status, result

    return (
        "OK",
        200 if len(bought_ids) > 0 else 201,
        __sale_details_as_dict(member, room, products, order, now, bought_ids),
    )


def __sale_details_as_dict(member, room, products, order, now, bought_ids):
    (
        promille,
        is_ballmer_peaking,
        bp_minutes,
        bp_seconds,
        caffeine,
        cups,
        product_contains_caffeine,
        is_coffee_master,
        cost,
        give_multibuy_hint,
        sale_hints,
        member_has_low_balance,
        member_balance,
    ) = __set_local_values(member, room, products, order, now)

    return {
        'order': {
            'room': order.room.id,
            'member': order.member.id,
            'created_on': order.created_on,
            'items': bought_ids,
        },
        'promille': promille,
        'is_ballmer_peaking': is_ballmer_peaking,
        'bp_minutes': bp_minutes,
        'bp_seconds': bp_seconds,
        'caffeine': caffeine,
        'cups': cups,
        'product_contains_caffeine': product_contains_caffeine,
        'is_coffee_master': is_coffee_master,
        'cost': cost(),
        'give_multibuy_hint': give_multibuy_hint,
        'sale_hints': sale_hints,
        'member_has_low_balance': member_has_low_balance,
        'member_balance': member_balance,
    }


def __append_bought_ids_to_product_list(products, bought_ids, time_now, room):
    try:
        # Get the amount of unique items bought
        unique_product_dict = {}
        for unique_id in bought_ids:
            if unique_id not in unique_product_dict:
                unique_product_dict[unique_id] = 1
            else:
                unique_product_dict[unique_id] += 1

        # Add the given amount of different products
        for key, value in unique_product_dict.items():
            product = Product.objects.get(
                Q(pk=key),
                Q(active=True),
                Q(deactivate_date__gte=time_now) | Q(deactivate_date__isnull=True),
                Q(rooms__id=room.id) | Q(rooms=None),
            )
            products.extend([product for _ in range(value)])
    except Product.DoesNotExist:
        return "Invalid product id", 400, key
    return "OK", 200, None


def __execute_order(order):
    try:
        order.execute()
    except StregForbudError:
        return "Stregforbud", 403, None
    except NoMoreInventoryError:
        # @INCOMPLETE this should render with a different template
        return "Out of stock", 403, None
    return "OK", 200, None


def __set_local_values(member, room, products, order, now):
    promille = member.calculate_alcohol_promille()
    is_ballmer_peaking, bp_minutes, bp_seconds = ballmer_peak(promille)

    caffeine = member.calculate_caffeine_in_body()
    cups = caffeine_mg_to_coffee_cups(caffeine)
    product_contains_caffeine = any(product.caffeine_content_mg > 0 for product in products)
    is_coffee_master = member.is_leading_coffee_addict()

    cost = order.total

    give_multibuy_hint, sale_hints = _multibuy_hint(now, member)

    new_balance = Member.objects.get(pk=member.id).balance
    member_has_low_balance = new_balance < LOW_BALANCE_THRESHOLD
    member_balance = money(new_balance)

    # return it all
    return (
        promille,
        is_ballmer_peaking,
        bp_minutes,
        bp_seconds,
        caffeine,
        cups,
        product_contains_caffeine,
        is_coffee_master,
        cost,
        give_multibuy_hint,
        sale_hints,
        member_has_low_balance,
        member_balance,
    )


def api_version(request):
    return JsonResponse(
        {
            'version': settings.STREGSYSTEM_VERSION,
            'api_version': settings.STREGSYSTEM_API_VERSION,
        }
    )
