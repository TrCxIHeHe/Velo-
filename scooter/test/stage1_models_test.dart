import 'package:flutter_test/flutter_test.dart';
import 'package:scooter/features/ride/domain/models/fare_quote.dart';
import 'package:scooter/features/ride/domain/models/ride.dart';
import 'package:scooter/features/ride/domain/models/ride_token.dart';
import 'package:scooter/features/wallet/domain/models/wallet.dart';
import 'package:scooter/features/wallet/domain/models/wallet_transaction.dart';

void main() {
  test('Wallet reads the split paise funds', () {
    final w = Wallet.fromJson({
      'id': 'w', 'user_id': 'u', 'balance': 150.5, 'balance_paise': 15050,
      'real_balance_paise': 0, 'simulated_balance_paise': 15050,
      'currency': 'INR', 'updated_at': '2026-12-14T09:00:00Z',
    });
    expect(w.realBalancePaise, 0);
    expect(w.simulatedBalancePaise, 15050);
    expect(w.balancePaise, 15050);
  });

  test('Wallet falls back to legacy rupees (all demo credit)', () {
    final w = Wallet.fromJson({
      'id': 'w', 'user_id': 'u', 'balance': 248.5, 'currency': 'INR',
      'updated_at': '2026-12-14T09:00:00Z',
    });
    expect(w.simulatedBalancePaise, 24850);
    expect(w.realBalancePaise, 0);
  });

  test('transactions read paise, fund type and the new sources', () {
    final tx = WalletTransaction.fromJson({
      'id': 't', 'type': 'CREDIT', 'source': 'SIMULATED_TOPUP', 'fund_type': 'SIMULATED',
      'amount': 100.0, 'amount_paise': 10000, 'balance_after': 100.0, 'balance_after_paise': 10000,
      'fund_balance_after_paise': 10000, 'created_at': '2026-12-14T09:00:00Z',
    });
    expect(tx.source, WalletTransactionSource.simulatedTopup);
    expect(tx.fundType, FundType.simulated);
    expect(tx.isDemo, isTrue);
    expect(tx.amountPaise, 10000);
    expect(WalletTransactionSource.fromJson('LEGACY_OPENING_BALANCE'),
        WalletTransactionSource.legacyOpeningBalance);
    expect(WalletTransactionSource.fromJson('LEGACY_TOPUP'), WalletTransactionSource.legacyTopup);
    expect(FundType.fromJson('REAL'), FundType.real);
  });

  test('legacy transaction without paise fields falls back to rupees', () {
    final tx = WalletTransaction.fromJson({
      'id': 't', 'type': 'DEBIT', 'source': 'RIDE_FARE', 'amount': 20.5, 'balance_after': 79.5,
      'created_at': '2026-12-14T09:00:00Z',
    });
    expect(tx.amountPaise, 2050);
    expect(tx.balanceAfterPaise, 7950);
  });

  test('ride, token and quote expose the Stage 1 fields', () {
    final ride = Ride.fromJson({
      'id': 'r', 'user_id': 'u', 'start_dock_id': 'a', 'status': 'ACTIVE',
      'fare_amount': null, 'fare_paise': null, 'activation_source': 'SIMULATED',
      'fare_currency': 'INR', 'created_at': '2026-12-14T09:00:00Z',
    });
    expect(ride.isSimulated, isTrue);
    final done = Ride.fromJson({
      'id': 'r', 'user_id': 'u', 'start_dock_id': 'a', 'status': 'COMPLETED',
      'fare_amount': 25.5, 'fare_paise': 2550, 'fare_currency': 'INR',
      'created_at': '2026-12-14T09:00:00Z',
    });
    expect(done.farePaise, 2550);

    expect(RideToken.fromJson({
      'ride_token': 'rt2_x', 'ride_id': 'r', 'expires_in_seconds': 60, 'unlock_mode': 'SIMULATED',
    }).isSimulated, isTrue);
    expect(RideToken.fromJson({
      'ride_token': 'rt2_x', 'ride_id': 'r', 'expires_in_seconds': 60,
    }).unlockMode, 'HARDWARE');

    final q = FareQuote.fromJson({
      'origin_dock_id': 'a', 'destination_dock_id': 'b', 'fare_amount': 20.0, 'fare_paise': 2000,
      'currency': 'INR', 'pricing_strategy': 'fixed_dock_pair', 'wallet_balance': 1100.0,
      'funding_fund_type': 'SIMULATED', 'wallet_balance_paise': 1000, 'sufficient_balance': false,
    });
    expect(q.paidFromDemoCredit, isTrue);
    expect(q.walletBalancePaise, 1000);
    expect(q.sufficientBalance, isFalse);
  });
}
