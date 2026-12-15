import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:scooter/core/errors/app_exception.dart';
import 'package:scooter/features/wallet/domain/models/simulated_order.dart';
import 'package:scooter/features/wallet/domain/models/wallet.dart';
import 'package:scooter/features/wallet/domain/wallet_repository.dart';
import 'package:scooter/features/wallet/presentation/providers/wallet_providers.dart';

/// Lifecycle of one simulated (demo-credit) top-up.
sealed class TopUpState {
  const TopUpState();
}

final class TopUpIdle extends TopUpState {
  const TopUpIdle();
}

final class TopUpCreating extends TopUpState {
  const TopUpCreating(this.amountPaise);
  final int amountPaise;
}

final class TopUpConfirming extends TopUpState {
  const TopUpConfirming(this.order);
  final SimulatedOrder order;
}

/// Reached ONLY when the server reports the order as CREDITED.
final class TopUpCredited extends TopUpState {
  const TopUpCredited(this.order, this.wallet);
  final SimulatedOrder order;
  final Wallet wallet;
}

final class TopUpFailed extends TopUpState {
  const TopUpFailed(this.message, {this.code, this.retryableOrder});
  final String message;
  final String? code;

  /// Non-null when [SimulatedTopUpNotifier.retry] can confirm the same
  /// order again (the server credits an order at most once).
  final SimulatedOrder? retryableOrder;
}

/// Simulated top-up flow: create an order, then confirm it.
///
/// * In-flight guard: taps while a request runs are ignored, so a double tap
///   never creates two orders.
/// * A failed or interrupted confirm keeps the order; [retry] (or submitting
///   the same amount again) confirms the SAME order id, never a new one.
/// * "Credited" is shown only after the server returns status CREDITED.
class SimulatedTopUpNotifier extends StateNotifier<TopUpState> {
  SimulatedTopUpNotifier(this._repo, {this.onCredited}) : super(const TopUpIdle());

  final WalletRepository _repo;
  final Future<void> Function()? onCredited;

  bool _busy = false;
  SimulatedOrder? _pending;

  bool get isBusy => _busy;
  SimulatedOrder? get pendingOrder => _pending;

  Future<void> submit(int amountPaise) => _guarded(() async {
        var order = _pending;
        if (order == null || order.amountPaise != amountPaise) {
          state = TopUpCreating(amountPaise);
          order = await _repo.createSimulatedOrder(amountPaise);
          _pending = order;
        }
        await _confirm(order);
      });

  Future<void> retry() {
    final order = _pending;
    if (order == null) return Future.value();
    return _guarded(() => _confirm(order));
  }

  void reset() {
    if (_busy) return;
    _pending = null;
    state = const TopUpIdle();
  }

  Future<void> _confirm(SimulatedOrder order) async {
    state = TopUpConfirming(order);
    final result = await _repo.confirmSimulatedOrder(order.orderId);
    if (!result.order.isCredited) {
      state = TopUpFailed(
        'The demo credit was not added (status ${result.order.status}).',
        retryableOrder: result.order.isPending ? order : null,
      );
      if (!result.order.isPending) _pending = null;
      return;
    }
    _pending = null;
    state = TopUpCredited(result.order, result.wallet);
    await onCredited?.call();
  }

  Future<void> _guarded(Future<void> Function() action) async {
    if (_busy) return;
    _busy = true;
    try {
      await action();
    } on ApiException catch (e) {
      if (e.code == 'PAYMENT_ORDER_EXPIRED' || e.code == 'PAYMENT_ORDER_NOT_FOUND') {
        _pending = null; // the next attempt creates a fresh order
      }
      state = TopUpFailed(e.message, code: e.code, retryableOrder: _pending);
    } on AppException catch (e) {
      state = TopUpFailed(e.message, retryableOrder: _pending);
    } catch (_) {
      state = TopUpFailed('Something went wrong. Please try again.', retryableOrder: _pending);
    } finally {
      _busy = false;
    }
  }
}

final simulatedTopUpProvider =
    StateNotifierProvider.autoDispose<SimulatedTopUpNotifier, TopUpState>(
  (ref) => SimulatedTopUpNotifier(
    ref.watch(walletRepositoryProvider),
    onCredited: () => ref.read(walletNotifierProvider.notifier).refresh(),
  ),
);
