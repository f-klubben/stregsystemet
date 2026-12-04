from datetime import date
from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import TestCase

from stregsystem.dinero_api import DineroAPI, DineroConfigError
from stregsystem.dinero_payouts import (
    build_voucher_lines,
    push_payout,
    push_pending_payouts,
    sync_ledger,
    unsettled_difference,
)
from stregsystem.models import VippsLedgerEntry, VippsPayout

ACCOUNTS = {'bank': 55000, 'clearing': 58100, 'deposits': 1000, 'fees': 7220, 'other': 7290}


def entry(ledger_date, entry_type, amount, balance_after, psp, hour=10):
    return {
        'pspReference': psp,
        'time': f'{ledger_date}T{hour:02d}:00:00.000000Z',
        'ledgerDate': ledger_date,
        'entryType': entry_type,
        'reference': None,
        'currency': 'DKK',
        'amount': amount,
        'balanceBefore': balance_after - amount,
        'balanceAfter': balance_after,
        'recipientHandle': 'DK:90601',
    }


LEDGER = {
    date(2026, 11, 2): [
        entry('2026-11-02', 'capture', 20000, 20000, 'c1'),
        entry('2026-11-02', 'capture', 5000, 25000, 'c2', hour=11),
        entry('2026-11-02', 'refund', -5000, 20000, 'r1', hour=12),
    ],
    date(2026, 11, 3): [
        entry('2026-11-03', 'fees-retained', -300, 19700, 'f1', hour=1),
        dict(entry('2026-11-03', 'payout-scheduled', -19700, 0, 'p1', hour=2), reference='VIPPS 90601-1'),
        entry('2026-11-03', 'capture', 10000, 10000, 'c3', hour=9),
    ],
    date(2026, 11, 4): [
        entry('2026-11-04', 'payout-scheduled', -10000, 0, 'p2', hour=2),
    ],
}


def fake_report(ledger_date):
    if ledger_date >= date(2026, 11, 5):
        return [], True
    return LEDGER.get(ledger_date, []), False


def make_dinero(auto_book=False):
    dinero = DineroAPI(
        config={
            'client_id': 'id',
            'client_secret': 'secret',
            'organization_id': '42',
            'accounts': ACCOUNTS,
            'auto_book': auto_book,
        }
    )
    dinero.create_manual_voucher = MagicMock(return_value={'Guid': 'guid-1', 'Timestamp': 'ts-1'})
    dinero.book_manual_voucher = MagicMock(return_value={'Guid': 'guid-1', 'Timestamp': 'ts-2'})
    return dinero


class VippsLedgerSyncTests(TestCase):
    def test_requires_since_on_first_run(self):
        with self.assertRaises(ValueError):
            sync_ledger(fake_report, since=None, today=date(2026, 11, 10))

    def test_groups_entries_into_payouts(self):
        payouts = sync_ledger(fake_report, since=date(2026, 11, 1), today=date(2026, 11, 10))

        self.assertEqual([p.psp_reference for p in payouts], ['p1', 'p2'])
        p1, p2 = payouts
        self.assertEqual(p1.amount, 19700)
        self.assertEqual(
            list(p1.entries.values_list('psp_reference', flat=True)),
            ['c1', 'c2', 'r1', 'f1', 'p1'],
        )
        # The capture after the first payout on the same day belongs to the next payout.
        self.assertEqual(list(p2.entries.values_list('psp_reference', flat=True)), ['c3', 'p2'])
        self.assertEqual(unsettled_difference(p1), 0)
        self.assertEqual(unsettled_difference(p2), 0)

    def test_stops_at_open_date_and_resumes(self):
        sync_ledger(fake_report, since=date(2026, 11, 1), today=date(2026, 11, 10))
        self.assertEqual(VippsLedgerEntry.objects.count(), 7)

        report = MagicMock(side_effect=fake_report)
        payouts = sync_ledger(report, since=date(2026, 11, 1), today=date(2026, 11, 10))
        self.assertEqual(payouts, [])
        # Resumes after the last synced date instead of re-reading it.
        report.assert_called_once_with(date(2026, 11, 5))
        self.assertEqual(VippsLedgerEntry.objects.count(), 7)

    def test_never_reads_today(self):
        report = MagicMock(side_effect=fake_report)
        sync_ledger(report, since=date(2026, 11, 2), today=date(2026, 11, 3))
        report.assert_called_once_with(date(2026, 11, 2))


class DineroVoucherTests(TestCase):
    def setUp(self):
        sync_ledger(fake_report, since=date(2026, 11, 1), today=date(2026, 11, 10))
        self.p1 = VippsPayout.objects.get(psp_reference='p1')

    def test_voucher_lines(self):
        lines = build_voucher_lines(self.p1, ACCOUNTS)
        simplified = [(l['AccountNumber'], l['BalancingAccountNumber'], l['Amount']) for l in lines]
        self.assertEqual(
            simplified,
            [
                (58100, 1000, 250.0),  # captures: debit clearing, credit deposits
                (1000, 58100, 50.0),  # refunds: debit deposits, credit clearing
                (7220, 58100, 3.0),  # fees: debit fees, credit clearing
                (55000, 58100, 197.0),  # payout: debit bank, credit clearing
            ],
        )
        self.assertIn('2 stk', lines[0]['Description'])
        self.assertIn('VIPPS 90601-1', lines[-1]['Description'])

    def test_unknown_entry_type_goes_to_other_account(self):
        VippsLedgerEntry.objects.create(
            ledger_date=date(2026, 11, 3),
            position=99,
            psp_reference='x',
            entry_type='correction',
            time=self.p1.time,
            amount=-150,
            balance_after=0,
            payout=self.p1,
        )
        lines = build_voucher_lines(self.p1, ACCOUNTS)
        other = [l for l in lines if 'correction' in l['Description']][0]
        self.assertEqual((other['AccountNumber'], other['BalancingAccountNumber'], other['Amount']), (7290, 58100, 1.5))

    def test_push_creates_draft(self):
        dinero = make_dinero()
        push_payout(self.p1, dinero)

        self.p1.refresh_from_db()
        self.assertEqual(self.p1.status, VippsPayout.CREATED)
        self.assertEqual(self.p1.dinero_voucher_guid, 'guid-1')
        kwargs = dinero.create_manual_voucher.call_args.kwargs
        self.assertEqual(kwargs['voucher_date'], '2026-11-03')
        self.assertEqual(kwargs['external_reference'], 'vipps-payout:p1')
        dinero.book_manual_voucher.assert_not_called()

    def test_push_books_when_auto_book(self):
        dinero = make_dinero(auto_book=True)
        push_payout(self.p1, dinero)

        self.p1.refresh_from_db()
        self.assertEqual(self.p1.status, VippsPayout.BOOKED)
        dinero.book_manual_voucher.assert_called_once_with('guid-1', 'ts-1')

    def test_failed_booking_is_retried_without_duplicate_voucher(self):
        dinero = make_dinero(auto_book=True)
        dinero.book_manual_voucher.side_effect = Exception("boom")
        push_payout(self.p1, dinero)
        self.p1.refresh_from_db()
        self.assertEqual(self.p1.status, VippsPayout.FAILED)
        self.assertEqual(self.p1.dinero_voucher_guid, 'guid-1')

        dinero.book_manual_voucher.side_effect = None
        push_pending_payouts(dinero)
        self.p1.refresh_from_db()
        self.assertEqual(self.p1.status, VippsPayout.BOOKED)
        refs = [c.kwargs['external_reference'] for c in dinero.create_manual_voucher.call_args_list]
        self.assertEqual(refs.count('vipps-payout:p1'), 1)

    def test_pending_only_pushed_once(self):
        dinero = make_dinero()
        self.assertEqual(len(push_pending_payouts(dinero)), 2)
        self.assertEqual(len(push_pending_payouts(dinero)), 0)
        self.assertEqual(dinero.create_manual_voucher.call_count, 2)


class DineroConfigTests(TestCase):
    def test_missing_accounts(self):
        with self.assertRaises(DineroConfigError):
            DineroAPI(config={'client_id': 'a', 'client_secret': 'b', 'organization_id': 'c', 'accounts': {}})


class CreateDineroPayoutVouchersCommandTests(TestCase):
    @patch('stregsystem.management.commands.createdineropayoutvouchers.AccountingAPI')
    @patch('stregsystem.management.commands.createdineropayoutvouchers.DineroAPI')
    def test_command(self, dinero_cls, accounting_api):
        accounting_api.get_funds_report.side_effect = fake_report
        dinero_cls.return_value = make_dinero()

        out = StringIO()
        with patch('stregsystem.dinero_payouts.date') as date_mock:
            date_mock.today.return_value = date(2026, 11, 10)
            call_command('createdineropayoutvouchers', '--since=2026-11-01', stdout=out)

        self.assertIn('Found 2 new', out.getvalue())
        self.assertEqual(VippsPayout.objects.filter(status=VippsPayout.CREATED).count(), 2)
