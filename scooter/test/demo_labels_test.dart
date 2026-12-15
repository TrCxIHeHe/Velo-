import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:scooter/core/widgets/balance_card.dart';
import 'package:scooter/core/widgets/demo_badge.dart';
import 'package:scooter/core/widgets/transaction_tile.dart';
import 'package:scooter/features/wallet/domain/models/wallet_transaction.dart';
import 'package:scooter/features/wallet/presentation/providers/wallet_providers.dart';
import 'package:scooter/features/wallet/presentation/screens/recharge_screen.dart';

import 'support/fakes.dart';

Widget _app(Widget child) => MaterialApp(home: Scaffold(body: child));

WalletTransaction _tx(FundType fund) => WalletTransaction(
      id: 't', type: WalletTransactionType.credit, source: WalletTransactionSource.simulatedTopup,
      fundType: fund, amountPaise: 15050, balanceAfterPaise: 15050,
      createdAt: DateTime.utc(2026, 12, 14, 9),
    );

void main() {
  testWidgets('balance card shows real and demo credit separately', (tester) async {
    await tester.pumpWidget(_app(const BalanceCard(
      realBalancePaise: 0, simulatedBalancePaise: 15050, currency: 'INR')));
    expect(find.text('Real balance'), findsOneWidget);
    expect(find.text('Demo credit (simulated)'), findsOneWidget);
    expect(tester.widget<Text>(find.byKey(const Key('real-balance'))).data, '₹0.00');
    expect(tester.widget<Text>(find.byKey(const Key('demo-balance'))).data, '₹150.50');
    expect(find.textContaining('not real money'), findsOneWidget);
  });

  testWidgets('demo transactions carry a Demo badge; real ones do not', (tester) async {
    await tester.pumpWidget(_app(TransactionTile(transaction: _tx(FundType.simulated))));
    expect(find.byKey(const Key('tx-demo-badge')), findsOneWidget);
    expect(find.text('+₹150.50'), findsOneWidget);
    await tester.pumpWidget(_app(TransactionTile(transaction: _tx(FundType.real))));
    expect(find.byKey(const Key('tx-demo-badge')), findsNothing);
  });

  testWidgets('recharge screen always shows the demo-credit banner', (tester) async {
    await tester.pumpWidget(ProviderScope(
      overrides: [walletRepositoryProvider.overrideWithValue(FakeWalletRepository())],
      child: const MaterialApp(home: RechargeScreen()),
    ));
    expect(find.text(DemoCreditBanner.text), findsOneWidget);
    expect(find.text('Add Demo Credit'), findsWidgets);
    expect(find.textContaining('Razorpay'), findsNothing);
  });
}
