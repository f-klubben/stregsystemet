import datetime
import ipaddress
import logging
import re
import csv
from functools import wraps

from django.utils.dateparse import parse_datetime
from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import HttpResponse, HttpResponseForbidden
from django.test.runner import DiscoverRunner

from django.db.models import Count, F, Q, QuerySet
from django.utils import timezone

try:
    from oauth2_provider.decorators import protected_resource
except ImportError:
    # Ships with the OIDC provider; without it, token-protected endpoints are refused.
    protected_resource = None

import qrcode
import qrcode.image.svg

import urllib.parse

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from stregsystem.models import Category, Member, Sale, Product

logger = logging.getLogger(__name__)


def _forbidden(request, *args, **kwargs):
    return HttpResponseForbidden('Not available from this network.')


def client_ip(request):
    """
    The client IP as the nearest proxy saw it. Proxies append to X-Forwarded-For, so the last
    entry is the peer address; anything before it is client supplied.
    """
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[-1].strip()
    return forwarded or request.META.get('REMOTE_ADDR', '')


def is_onsite(request):
    try:
        ip = ipaddress.ip_address(client_ip(request))
    except ValueError:
        return False
    for cidr in settings.ONSITE_CIDRS:
        try:
            if ip in ipaddress.ip_network(cidr, strict=False):
                return True
        except ValueError:
            logger.warning('Ignoring invalid ONSITE_CIDRS entry: %r', cidr)
    return False


def onsite_only(view):
    """Restricts an endpoint to the club network."""

    @wraps(view)
    def _view(request, *args, **kwargs):
        if is_onsite(request):
            return view(request, *args, **kwargs)
        return _forbidden(request)

    return _view


def onsite_or_scope(scope):
    """Allows off-site requests with an OIDC token carrying the given scope."""

    def decorator(view):
        @wraps(view)
        def _view(request, *args, **kwargs):
            if is_onsite(request):
                return view(request, *args, **kwargs)
            if protected_resource is None:
                return _forbidden(request)
            return protected_resource(scopes=[scope])(view)(request, *args, **kwargs)

        return _view

    return decorator


def scope_only(scope):
    """Requires an OIDC token carrying the given scope, from any network."""

    def decorator(view):
        if protected_resource is None:
            return _forbidden
        return protected_resource(scopes=[scope])(view)

    return decorator


def make_active_productlist_query(queryset) -> QuerySet:
    now = timezone.now()
    # Create a query for the set of products that MIGHT be active. Might
    # because they can be out of stock. Which we compute later
    active_candidates = queryset.filter(
        Q(active=True)
        & (Q(deactivate_date=None) | Q(deactivate_date__gte=now))
        & (Q(start_date__isnull=True) | Q(start_date__lte=now.date()))
    )
    # This query selects all the candidates that are out of stock.
    candidates_out_of_stock = (
        active_candidates.filter(sale__timestamp__gt=F("start_date"))
        .annotate(c=Count("sale__id"))
        .filter(c__gte=F("quantity"))
        .values("id")
    )
    # We can now create a query that selects all the candidates which are not
    # out of stock.
    return active_candidates.exclude(Q(start_date__isnull=False) & Q(id__in=candidates_out_of_stock))


def make_inactive_productlist_query(queryset) -> QuerySet:
    now = timezone.now()
    # Create a query of things which are definitively inactive. Some of the ones
    # filtered here might be out of stock, but we include that later.
    inactive_candidates = queryset.exclude(
        Q(active=True) & (Q(deactivate_date=None) | Q(deactivate_date__gte=now))
    ).values("id")
    inactive_out_of_stock = (
        queryset.filter(sale__timestamp__gt=F("start_date"))
        .annotate(c=Count("sale__id"))
        .filter(c__gte=F("quantity"))
        .values("id")
    )
    return queryset.filter(Q(id__in=inactive_candidates) | Q(id__in=inactive_out_of_stock))


def make_room_specific_query(room) -> QuerySet:
    return Q(rooms__id=room) | Q(rooms=None)


def make_unprocessed_signups_query() -> QuerySet:
    from stregsystem.models import PendingSignup, ApprovalModel

    return PendingSignup.objects.filter(status__exact=ApprovalModel.UNSET)


def unprocessed_mobilepayments_filter() -> Q:
    from stregsystem.models import ApprovalModel

    return Q(payment__isnull=True) & Q(status__exact=ApprovalModel.UNSET)


def make_unprocessed_mobilepayment_query() -> QuerySet:
    from stregsystem.models import MobilePayment  # import locally to avoid circular import

    return MobilePayment.objects.filter(unprocessed_mobilepayments_filter()).order_by('-timestamp')


def make_processed_mobilepayment_query() -> QuerySet:
    from stregsystem.models import MobilePayment  # import locally to avoid circular import

    return MobilePayment.objects.filter(
        Q(payment__isnull=True) & Q(member__isnull=False) & Q(status__in=[MobilePayment.APPROVED])
    )


def make_unprocessed_member_filled_mobilepayment_query() -> QuerySet:
    from stregsystem.models import MobilePayment  # import locally to avoid circular import
    from stregsystem.views import MINIMUM_TOPUP_AMOUNT

    return MobilePayment.objects.filter(
        unprocessed_mobilepayments_filter() & Q(amount__gte=MINIMUM_TOPUP_AMOUNT) & Q(member__isnull=False)
    )


def make_unprocessed_membership_payment_query() -> QuerySet:
    from stregsystem.models import MobilePayment

    return MobilePayment.objects.filter(
        unprocessed_mobilepayments_filter()
        & Q(member__isnull=True)
        & Q(comment__regex=r'^signup:[0-9a-fA-F-]{36}\+.{1,16}$')
    )


def date_to_midnight(date):
    """
    Converts a datetime.date to a datetime of the same date at midnight.

    :param date: date to convert
    :return: the date as a timezone aware datetime at midnight
    """
    return timezone.make_aware(timezone.datetime(date.year, date.month, date.day, 0, 0))


def parse_csv_and_create_mobile_payments(csv_file):
    imported_transactions, duplicate_transactions = 0, 0
    import csv

    # get csv reader and ignore header
    reader = csv.reader(csv_file[1:], delimiter=';', quotechar='"')
    for row in reader:
        from stregsystem.models import MobilePayment

        mobile_payment = MobilePayment(
            member=None,
            amount=row[2].replace(',', ''),
            timestamp=parse_datetime(row[3]),
            customer_name=row[4],
            transaction_id=row[7],
            comment=row[6],
            payment=None,
        )
        try:
            # unique constraint on transaction_id and payment-foreign key must hold before saving new object
            mobile_payment.validate_unique()

            # do case insensitive exact match on active members
            mobile_payment.member = mobile_payment_exact_match_member(mobile_payment.comment)
            mobile_payment.save()
            imported_transactions += 1
        except ValidationError:
            duplicate_transactions += 1
    return imported_transactions, duplicate_transactions


def mobile_payment_exact_match_member(comment):
    from stregsystem.models import Member

    match = Member.objects.filter(username__iexact=comment.strip(), active=True)
    if match.count() == 1:
        return match.get()
    elif match.count() > 1:
        # something is very wrong, there should be no active users which are duplicates post PR #178
        raise RuntimeError("Duplicate usernames found at MobilePayment import. Should not exist post PR #178")


def strip_emoji(text):
    # allowlist decided by string.printables and all unique chars from usernames
    return re.sub(
        '[^a-zA-Z0-9äåæéëöø!"#$%&()*+,\-_./:;<=>?@\\\^`\]{|}~£§¶Ø\s]',
        '',
        text,
    ).strip()


def qr_code(data) -> HttpResponse:
    response = HttpResponse(content_type="image/svg+xml")
    qr = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathFillImage)
    qr.save(response)

    return response


def mobilepay_launch_uri(comment: str, amount: float) -> str:
    query = {'phone': '90601', 'comment': comment}

    if amount is not None:
        query['amount'] = amount

    return 'mobilepay://send?{}'.format(urllib.parse.urlencode(query))


class stregsystemTestRunner(DiscoverRunner):
    def __init__(self, *args, **kwargs):
        settings.TEST_MODE = True
        super(stregsystemTestRunner, self).__init__(*args, **kwargs)


class PaymentToolException(RuntimeError):
    """
    Structured exception for runtime error due to race condition during submission of Paymenttool form
    """

    def __init__(self, racy_mbpayments: QuerySet):
        self.racy_mbpayments = racy_mbpayments
        self.inconsistent_mbpayments_count = self.racy_mbpayments.count()
        self.inconsistent_transaction_ids = [x.transaction_id for x in self.racy_mbpayments]


class fakefile:
    data = ""

    def write(self, data):
        self.data += data


# little function to make sure the csv data always has the same format
def rows_to_csv(rows) -> str:
    file = fakefile()
    # Converting elements in rows to strings to ensure it can be written to the file object
    csv.writer(file).writerows([[str(item) for item in row] for row in rows])
    return file.data


def get_member_rankings_current_year(member):
    now = timezone.now()
    from_date = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    to_date = now
    return get_member_rankings(member, from_date, to_date)


def get_member_rankings_current_month(member):
    now = timezone.now()
    from_date = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    to_date = now
    return get_member_rankings(member, from_date, to_date)


def get_product_ids_for_category(category: "Category") -> list[int]:
    from stregsystem.models import Product

    return list(Product.objects.filter(categories=category).values_list('id', flat=True))


def get_category_product_ids(categories: list["Category"]) -> dict["Category", list[int]]:
    return {category: get_product_ids_for_category(category) for category in categories}


def _sales(product_ids, from_date, to_date):
    from stregsystem.models import Sale

    return Sale.objects.filter(
        product_id__in=product_ids,
        timestamp__gt=from_date,
        timestamp__lte=to_date,
    ).order_by()  # clear any default ordering so it doesn't leak into GROUP BY


def ranking(member, product_ids, from_date, to_date, my_count: int | None = None) -> tuple[int, int]:
    sales = _sales(product_ids, from_date, to_date)
    total = sales.aggregate(n=Count('member', distinct=True))['n']

    if my_count is None:
        my_count = sales.filter(member=member).count()
    if my_count == 0:
        return 0, total

    per_member = sales.values('member').annotate(c=Count('id'))
    # members strictly ahead of me, plus tied members with an earlier username
    # (matches the old ORDER BY -sale__count, username)
    ahead = per_member.filter(c__gt=my_count).count()
    tied_ahead = per_member.filter(c=my_count, member__username__lt=member.username).count()
    return ahead + tied_ahead + 1, total


def category_per_uni_day(member, product_ids, from_date, to_date, my_count: int | None = None) -> str:
    if my_count is None:
        my_count = sale_count_for_product(member, product_ids, from_date, to_date)
    if my_count == 0:
        return "0.00"
    university_days = (to_date - from_date).days * 162.14 / 365  # university workdays in 2021
    university_days = max(university_days, 1)  # avoid division by zero if from_date == to_date
    return "{:.2f}".format(my_count / university_days)


def sale_count_for_product(member, product_ids, from_date, to_date) -> int:
    return _sales(product_ids, from_date, to_date).filter(member=member).count()


def get_member_rankings(member, from_date, to_date):
    from stregsystem.models import Category

    category_product_ids = get_category_product_ids(list(Category.objects.all()))

    result = {}
    for category, product_ids in category_product_ids.items():
        my_count = sale_count_for_product(member, product_ids, from_date, to_date)
        result[category] = (
            ranking(member, product_ids, from_date, to_date, my_count=my_count),
            category_per_uni_day(member, product_ids, from_date, to_date, my_count=my_count),
            my_count,
        )
    return result
