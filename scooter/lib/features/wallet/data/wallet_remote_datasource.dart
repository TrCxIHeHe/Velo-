import 'package:dio/dio.dart';
import 'package:scooter/core/constants/api_constants.dart';
import 'package:scooter/core/errors/app_exception.dart';
import 'package:scooter/features/wallet/domain/models/razorpay_order.dart';
import 'package:scooter/features/wallet/domain/models/simulated_order.dart';
import 'package:scooter/features/wallet/domain/models/wallet.dart';
import 'package:scooter/features/wallet/domain/models/wallet_transaction.dart';
import 'package:scooter/features/wallet/domain/wallet_repository.dart';

class WalletRemoteDataSource {
  const WalletRemoteDataSource(this._dio);

  final Dio _dio;

  Future<Wallet> getBalance() async {
    try {
      final r = await _dio.get(ApiConstants.wallet);
      return Wallet.fromJson(r.data['data'] as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  Future<TransactionPage> listTransactions({int skip = 0, int limit = 20}) async {
    try {
      final r = await _dio.get(
        ApiConstants.walletTransactions,
        queryParameters: {'skip': skip, 'limit': limit},
      );
      return TransactionPage.fromJson(r.data['data'] as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  /// Razorpay (retained for Stage 3; the server answers 503 in Stage 1).
  Future<RazorpayOrder> createRazorpayOrder(int amountPaise) async {
    try {
      final r = await _dio.post(
        ApiConstants.paymentsOrders,
        data: {'amount_paise': amountPaise},
      );
      return RazorpayOrder.fromJson(r.data['data'] as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  /// Creates a PENDING simulated top-up order (demo credit).
  Future<SimulatedOrder> createSimulatedOrder(int amountPaise) async {
    try {
      final r = await _dio.post(
        ApiConstants.simulatedOrders,
        data: {'amount_paise': amountPaise},
      );
      return SimulatedOrder.fromJson(r.data['data'] as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  /// Credits the order to the SIMULATED fund exactly once; safe to repeat.
  Future<SimulatedConfirmation> confirmSimulatedOrder(String orderId) async {
    try {
      final r = await _dio.post('${ApiConstants.simulatedOrders}/$orderId/confirm');
      final data = r.data['data'] as Map<String, dynamic>;
      return SimulatedConfirmation(
        order: SimulatedOrder.fromJson(data['order'] as Map<String, dynamic>),
        wallet: Wallet.fromJson(data['wallet'] as Map<String, dynamic>),
      );
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  Future<SimulatedOrder> getSimulatedOrder(String orderId) async {
    try {
      final r = await _dio.get('${ApiConstants.simulatedOrders}/$orderId');
      return SimulatedOrder.fromJson(r.data['data'] as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  AppException _map(DioException e) {
    if (e.response != null) {
      if (e.response!.statusCode == 401) return const UnauthorizedException();
      try {
        final err = e.response!.data['error'] as Map<String, dynamic>;
        return ApiException(
          code: err['code'] as String,
          message: err['message'] as String,
        );
      } catch (_) {}
    }
    return const NetworkException();
  }
}
