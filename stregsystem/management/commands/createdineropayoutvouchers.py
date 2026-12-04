import logging

from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_date

from stregsystem.dinero_api import DineroAPI, DineroConfigError
from stregsystem.dinero_payouts import sync_ledger, push_pending_payouts
from stregsystem.models import VippsPayout
from stregsystem.vipps_api import AccountingAPI


class Command(BaseCommand):
    help = (
        "Finds Vipps MobilePay payouts to the bank account (Report API funds ledger) and creates "
        "a Dinero voucher ('bilag') for each of them. Meant to run daily from cron."
    )

    logger = logging.getLogger(__name__)

    def add_arguments(self, parser):
        parser.add_argument(
            '--since',
            type=parse_date,
            help=(
                "First ledger date (YYYY-MM-DD) to read on the very first run. Use the day after the "
                "last payout that was booked by hand. Ignored once anything has been synced."
            ),
        )
        parser.add_argument(
            '--sync-only',
            action='store_true',
            help="Only download ledger entries and detect payouts; do not contact Dinero.",
        )

    def handle(self, *args, **options):
        dinero = None
        if not options['sync_only']:
            try:
                dinero = DineroAPI()
            except DineroConfigError as e:
                raise CommandError(str(e))

        try:
            payouts = sync_ledger(AccountingAPI.get_funds_report, since=options['since'])
        except ValueError as e:
            raise CommandError(str(e))
        self.stdout.write(f"[dinero] Found {len(payouts)} new Vipps MobilePay payout(s)")

        if dinero is None:
            return

        pushed = push_pending_payouts(dinero)
        for payout in pushed:
            if payout.status == VippsPayout.FAILED:
                self.stdout.write(self.style.ERROR(f"[dinero] {payout}: {payout.error}"))
            else:
                self.stdout.write(self.style.SUCCESS(f"[dinero] {payout} -> {payout.dinero_voucher_guid}"))
