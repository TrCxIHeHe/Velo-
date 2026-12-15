import 'package:scooter/features/wallet/data/wallet_remote_datasource.dart';
import 'package:scooter/features/wallet/domain/models/razorpay_order.dart';
import 'package:scooter/features/wallet/domain/models/simulated_order.dart';
import 'package:scooter/features/wallet/domain/models/wallet.dart';
import 'package:scooter/features/wallet/domain/models/wallet_transaction.dart';
import 'package:scooter/features/wallet/domain/wallet_repository.dart';

class WalletRepositoryImpl implements WalletRepository {
  const WalletRepositoryImpl(this._remote);

  final WalletRemoteDataSource _remote;

  @override
  Future<Wallet> getBalance() => _remote.getBalance();

  @override
  Future<TransactionPage> listTransactions({int skip = 0, int limit = 20}) =>
      _remote.listTransactions(skip: skip, limit: limit);

  @override
  Future<RazorpayOrder> createRazorpayOrder(int amountPaise) =>
      _remote.createRazorpayOrder(amountPaise);

  @override
  Future<SimulatedOrder> createSimulatedOrder(int amountPaise) =>
      _remote.createSimulatedOrder(amountPaise);

  @override
  Future<SimulatedConfirmation> confirmSimulatedOrder(String orderId) =>
      _remote.confirmSimulatedOrder(orderId);

  @override
  Future<SimulatedOrder> getSimulatedOrder(String orderId) =>
      _remote.getSimulatedOrder(orderId);
}
