import 'package:scooter/features/wallet/domain/models/razorpay_order.dart';
import 'package:scooter/features/wallet/domain/models/simulated_order.dart';
import 'package:scooter/features/wallet/domain/models/wallet.dart';
import 'package:scooter/features/wallet/domain/models/wallet_transaction.dart';

/// Result of confirming a simulated order.
class SimulatedConfirmation {
  const SimulatedConfirmation({required this.order, required this.wallet});

  final SimulatedOrder order;
  final Wallet wallet;
}

abstract interface class WalletRepository {
  Future<Wallet> getBalance();

  Future<TransactionPage> listTransactions({int skip = 0, int limit = 20});

  /// Razorpay (retained for Stage 3; unused in Stage 1).
  Future<RazorpayOrder> createRazorpayOrder(int amountPaise);

  /// Simulated top-up (Stage 1 demo credit, never real money).
  Future<SimulatedOrder> createSimulatedOrder(int amountPaise);

  Future<SimulatedConfirmation> confirmSimulatedOrder(String orderId);

  Future<SimulatedOrder> getSimulatedOrder(String orderId);
}
