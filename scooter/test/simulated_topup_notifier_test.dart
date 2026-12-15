import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:scooter/core/errors/app_exception.dart';
import 'package:scooter/features/wallet/domain/models/razorpay_order.dart';
import 'package:scooter/features/wallet/domain/models/simulated_order.dart';
import 'package:scooter/features/wallet/domain/models/wallet.dart';
import 'package:scooter/features/wallet/domain/models/wallet_transaction.dart';
import 'package:scooter/features/wallet/domain/wallet_repository.dart';
import 'package:scooter/features/wallet/presentation/providers/simulated_topup_notifier.dart';

SimulatedOrder _order(String id, int paise, String status) => SimulatedOrder(
      orderId: id,
      amountPaise: paise,
      currency: 'INR',
      status: status,
      expiresAt: DateTime.utc(2026, 12, 14, 10),
    );

Wallet _wallet(int simulated) => Wallet(
      id: 'w', userId: 'u', realBalancePaise: 0, simulatedBalancePaise: simulated,
      currency: 'INR', updatedAt: DateTime.utc(2026, 12, 14),
    );

class _ScriptedRepo implements WalletRepository {
  int creates = 0;
  final List<String> confirms = [];
  Completer<void>? createGate;

  /// Responses for successive confirm calls.
  final List<FutureOr<SimulatedConfirmation> Function(String orderId)> confirmScript = [];

  @override
  Future<SimulatedOrder> createSimulatedOrder(int amountPaise) async {
    creates++;
    if (createGate != null) await createGate!.future;
    return _order('order-$creates', amountPaise, 'PENDING');
  }

  @override
  Future<SimulatedConfirmation> confirmSimulatedOrder(String orderId) async {
    confirms.add(orderId);
    return confirmScript.removeAt(0)(orderId);
  }

  @override
  Future<Wallet> getBalance() => throw UnimplementedError();
  @override
  Future<TransactionPage> listTransactions({int skip = 0, int limit = 20}) => throw UnimplementedError();
  @override
  Future<RazorpayOrder> createRazorpayOrder(int amountPaise) => throw UnimplementedError();
  @override
  Future<SimulatedOrder> getSimulatedOrder(String orderId) => throw UnimplementedError();
}

SimulatedConfirmation _credited(String id, int paise) =>
    SimulatedConfirmation(order: _order(id, paise, 'CREDITED'), wallet: _wallet(paise));

void main() {
  test('double submit while in flight creates ONE order', () async {
    final repo = _ScriptedRepo()..createGate = Completer<void>();
    repo.confirmScript.add((id) => _credited(id, 10000));
    final notifier = SimulatedTopUpNotifier(repo);
    final first = notifier.submit(10000);
    final second = notifier.submit(10000); // ignored: in flight
    repo.createGate!.complete();
    await Future.wait([first, second]);
    expect(repo.creates, 1);
    expect(repo.confirms, ['order-1']);
    expect(notifier.state, isA<TopUpCredited>());
  });

  test('a failed confirm is retried with the SAME order id', () async {
    final repo = _ScriptedRepo();
    repo.confirmScript
      ..add((_) => throw const NetworkException())
      ..add((id) => _credited(id, 5000));
    var refreshed = 0;
    final notifier = SimulatedTopUpNotifier(repo, onCredited: () async => refreshed++);

    await notifier.submit(5000);
    final failed = notifier.state as TopUpFailed;
    expect(failed.retryableOrder?.orderId, 'order-1');

    await notifier.retry();
    expect(repo.creates, 1);
    expect(repo.confirms, ['order-1', 'order-1']);
    expect(notifier.state, isA<TopUpCredited>());
    expect(refreshed, 1);
  });

  test('resubmitting the same amount after a failure reuses the order', () async {
    final repo = _ScriptedRepo();
    repo.confirmScript
      ..add((_) => throw const NetworkException())
      ..add((id) => _credited(id, 5000));
    final notifier = SimulatedTopUpNotifier(repo);
    await notifier.submit(5000);
    await notifier.submit(5000);
    expect(repo.creates, 1);
    expect(repo.confirms, ['order-1', 'order-1']);
  });

  test('credited is shown only when the server says CREDITED', () async {
    final repo = _ScriptedRepo();
    repo.confirmScript.add((id) => SimulatedConfirmation(
          order: _order(id, 5000, 'PENDING'), wallet: _wallet(0)));
    final notifier = SimulatedTopUpNotifier(repo);
    await notifier.submit(5000);
    expect(notifier.state, isA<TopUpFailed>());
    expect(notifier.state, isNot(isA<TopUpCredited>()));
  });

  test('an expired order is dropped; the next attempt creates a new one', () async {
    final repo = _ScriptedRepo();
    repo.confirmScript
      ..add((_) => throw const ApiException(code: 'PAYMENT_ORDER_EXPIRED', message: 'expired'))
      ..add((id) => _credited(id, 5000));
    final notifier = SimulatedTopUpNotifier(repo);
    await notifier.submit(5000);
    expect((notifier.state as TopUpFailed).retryableOrder, isNull);
    await notifier.submit(5000);
    expect(repo.creates, 2);
    expect(repo.confirms, ['order-1', 'order-2']);
  });
}
