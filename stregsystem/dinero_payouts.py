"""
Creates a Dinero voucher ("bilag") for the treasurer every time Vipps MobilePay pays out
to the bank account.

Vipps MobilePay does not offer a webhook for payouts (the Webhooks API only covers ePayment
events), so payouts are discovered from the Report API "funds" ledger, where they show up as
`payout-scheduled` entries. Every entry since the previous payout belongs to that payout, so
one voucher is created per payout, with these lines (amounts in DKK):

  capture           debit clearing   / credit deposits   (MobilePay deposits from members)
  refund            debit deposits   / credit clearing
  fees-retained     debit fees       / credit clearing
  other entry types debit/credit other ↔ clearing depending on sign
  payout-scheduled  debit bank       / credit clearing

`clearing` is the "Vipps MobilePay tilgodehavende" balance account, which then always equals
the balance held at Vipps MobilePay.
"""

import logging
from collections import OrderedDict
from datetime import date, timedelta
from decimal import Decimal
from typing import Callable, Optional

from django.db import transaction
from django.db.models import Q
from django.utils.dateparse import parse_datetime, parse_date

from stregsystem.dinero_api import DineroAPI
from stregsystem.models import VippsLedgerEntry, VippsPayout

logger = logging.getLogger(__name__)

# Do not look further back than this in a single run.
MAX_DAYS_PER_RUN = 62

ENTRY_DESCRIPTIONS = {
    VippsLedgerEntry.CAPTURE: "MobilePay indbetalinger",
    VippsLedgerEntry.REFUND: "MobilePay refunderinger",
    VippsLedgerEntry.FEES_RETAINED: "MobilePay gebyrer",
}


def ore_to_dkk(amount: int) -> float:
    return float(Decimal(amount) / 100)


# ------------------------------------------------------------------ ledger sync


def next_ledger_date(since: Optional[date]) -> Optional[date]:
    """The first ledger date that has not been synced yet."""
    last = VippsLedgerEntry.objects.order_by('-ledger_date').values_list('ledger_date', flat=True).first()
    if last is not None:
        return last + timedelta(days=1)
    return since


@transaction.atomic
def store_ledger_date(ledger_date: date, items: list) -> list:
    """
    Stores the (closed) ledger entries of a single date and groups entries into payouts.
    :return: The payouts discovered on that date.
    """
    payouts = []
    for position, item in enumerate(items):
        entry = VippsLedgerEntry.objects.create(
            ledger_date=parse_date(item['ledgerDate']) or ledger_date,
            position=position,
            psp_reference=item.get('pspReference') or '',
            entry_type=item['entryType'],
            time=parse_datetime(item['time']),
            amount=int(item['amount']),
            balance_after=int(item['balanceAfter']),
        )
        if entry.entry_type != VippsLedgerEntry.PAYOUT:
            continue

        payout = VippsPayout.objects.create(
            psp_reference=entry.psp_reference or f"{entry.ledger_date}#{position}",
            ledger_date=entry.ledger_date,
            time=entry.time,
            amount=-entry.amount,
            bank_reference=item.get('reference') or '',
        )
        # Everything up to and including the payout entry, not yet settled by an earlier payout.
        VippsLedgerEntry.objects.filter(payout__isnull=True).filter(
            Q(ledger_date__lt=entry.ledger_date) | Q(ledger_date=entry.ledger_date, position__lte=position)
        ).update(payout=payout)
        payouts.append(payout)
    return payouts


def sync_ledger(fetch_funds_report: Callable, since: Optional[date], today: Optional[date] = None) -> list:
    """
    Downloads all closed ledger dates that have not been synced yet.
    :param fetch_funds_report: callable(date) -> (items, try_later), e.g. AccountingAPI.get_funds_report
    :param since: First date to sync when nothing has been synced before.
    :return: newly discovered payouts
    """
    today = today or date.today()
    current = next_ledger_date(since)
    if current is None:
        raise ValueError("Nothing has been synced yet; a start date (--since) is required.")

    payouts = []
    for _ in range(MAX_DAYS_PER_RUN):
        if current >= today:  # today's ledger date is never closed
            break
        items, try_later = fetch_funds_report(current)
        if try_later:
            logger.info(f"Vipps ledger date {current} is not closed yet, stopping")
            break
        payouts.extend(store_ledger_date(current, items))
        current += timedelta(days=1)
    return payouts


# --------------------------------------------------------------- voucher lines


def build_voucher_lines(payout: VippsPayout, accounts: dict, vat_codes: Optional[dict] = None) -> list:
    """Builds Dinero ManuelVoucherLineCreateModel dicts for a payout."""
    vat_codes = vat_codes or {}
    other_account = accounts.get('other') or accounts['fees']

    # Sum per entry type, keeping first-seen order.
    totals = OrderedDict()
    counts = {}
    for entry in payout.entries.order_by('ledger_date', 'position'):
        totals[entry.entry_type] = totals.get(entry.entry_type, 0) + entry.amount
        counts[entry.entry_type] = counts.get(entry.entry_type, 0) + 1

    lines = []

    def add_line(description, debit_role, credit_role, amount_ore):
        if amount_ore == 0:
            return
        if amount_ore < 0:  # a negative amount swaps debit and credit
            debit_role, credit_role, amount_ore = credit_role, debit_role, -amount_ore
        lines.append(
            {
                'Description': description,
                'AccountNumber': _account(accounts, other_account, debit_role),
                'BalancingAccountNumber': _account(accounts, other_account, credit_role),
                'Amount': ore_to_dkk(amount_ore),
                'AccountVatCode': vat_codes.get(debit_role),
                'BalancingAccountVatCode': vat_codes.get(credit_role),
            }
        )

    for entry_type, total in totals.items():
        n = counts[entry_type]
        if entry_type == VippsLedgerEntry.PAYOUT:
            continue
        elif entry_type == VippsLedgerEntry.CAPTURE:
            add_line(f"{ENTRY_DESCRIPTIONS[entry_type]} ({n} stk)", 'clearing', 'deposits', total)
        elif entry_type == VippsLedgerEntry.REFUND:
            add_line(f"{ENTRY_DESCRIPTIONS[entry_type]} ({n} stk)", 'clearing', 'deposits', total)
        elif entry_type == VippsLedgerEntry.FEES_RETAINED:
            add_line(ENTRY_DESCRIPTIONS[entry_type], 'clearing', 'fees', total)
        else:
            add_line(f"MobilePay {entry_type} ({n} stk)", 'clearing', 'other', total)

    description = f"MobilePay udbetaling {payout.ledger_date.isoformat()}"
    if payout.bank_reference:
        description += f" ({payout.bank_reference})"
    add_line(description, 'bank', 'clearing', payout.amount)
    return lines


def _account(accounts: dict, other_account, role: str) -> int:
    return int(other_account if role == 'other' else accounts[role])


def unsettled_difference(payout: VippsPayout) -> int:
    """
    Difference (øre) between the payout and the entries grouped into it. Non-zero when the
    Vipps balance was not empty before the period (e.g. the first payout after --since). The
    difference simply stays on the clearing account.
    """
    return payout.amount - sum(e.amount for e in payout.entries.exclude(entry_type=VippsLedgerEntry.PAYOUT))


# ----------------------------------------------------------------- push to Dinero


def push_payout(payout: VippsPayout, dinero: DineroAPI) -> VippsPayout:
    """Creates (and optionally books) the Dinero voucher for a payout. Safe to retry."""
    try:
        if not payout.dinero_voucher_guid:
            lines = build_voucher_lines(payout, dinero.accounts, dinero.vat_codes)
            diff = unsettled_difference(payout)
            if diff:
                logger.warning(
                    f"Vipps payout {payout.psp_reference}: entries differ from payout by {diff} øre, "
                    f"the difference is left on the clearing account"
                )
            voucher = dinero.create_manual_voucher(
                voucher_date=payout.ledger_date.isoformat(),
                lines=lines,
                external_reference=f"vipps-payout:{payout.psp_reference}",
            )
            payout.dinero_voucher_guid = voucher['Guid']
            payout.dinero_timestamp = voucher.get('Timestamp') or ''
            payout.status = VippsPayout.CREATED
            payout.error = ''
            payout.save()

        if dinero.auto_book and payout.status != VippsPayout.BOOKED:
            booked = dinero.book_manual_voucher(payout.dinero_voucher_guid, payout.dinero_timestamp)
            payout.dinero_timestamp = booked.get('Timestamp') or payout.dinero_timestamp
            payout.status = VippsPayout.BOOKED
            payout.error = ''
            payout.save()
    except Exception as e:
        logger.exception(f"Failed creating Dinero voucher for Vipps payout {payout.psp_reference}")
        # Keep the guid (if any) so a retry books instead of creating a duplicate voucher.
        payout.status = VippsPayout.FAILED
        payout.error = str(e)[:4000]
        payout.save()
    return payout


def push_pending_payouts(dinero: DineroAPI) -> list:
    statuses = [VippsPayout.PENDING, VippsPayout.FAILED]
    if dinero.auto_book:
        statuses.append(VippsPayout.CREATED)
    return [push_payout(p, dinero) for p in VippsPayout.objects.filter(status__in=statuses).order_by('ledger_date')]
