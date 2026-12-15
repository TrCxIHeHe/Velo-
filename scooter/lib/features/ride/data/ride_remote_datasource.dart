import 'package:dio/dio.dart';
import 'package:scooter/core/constants/api_constants.dart';
import 'package:scooter/core/errors/app_exception.dart';
import 'package:scooter/features/ride/domain/models/fare_quote.dart';
import 'package:scooter/features/ride/domain/models/ride.dart';
import 'package:scooter/features/ride/domain/models/ride_token.dart';

class RideRemoteDataSource {
  const RideRemoteDataSource(this._dio);

  final Dio _dio;

  Future<Ride> getRide(String id) async {
    try {
      final r = await _dio.get('${ApiConstants.rides}/$id');
      return Ride.fromJson(r.data['data'] as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  Future<Ride?> getActiveRide() async {
    try {
      final r = await _dio.get('${ApiConstants.rides}/active');
      final data = r.data['data'];
      if (data == null) return null;
      return Ride.fromJson(data as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  Future<RideToken> requestToken(
    String dockId, {
    String? destinationDockId,
  }) async {
    try {
      final r = await _dio.post(
        '${ApiConstants.rides}/token',
        data: {
          'dock_id': dockId,
          if (destinationDockId != null)
            'destination_dock_id': destinationDockId,
        },
      );
      return RideToken.fromJson(r.data['data'] as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  /// Cancels a PENDING ride (e.g. the user left the QR screen). Idempotent on
  /// the server for rides that are already CANCELLED/EXPIRED.
  /// Owner-only SIMULATED activation at a demo dock (no physical unlock).
  Future<Ride> simulateUnlock(String rideId) async {
    try {
      final r = await _dio.post('${ApiConstants.rides}/$rideId/simulate-unlock');
      return Ride.fromJson(r.data['data'] as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  Future<Ride> cancelRide(String rideId) async {
    try {
      final r = await _dio.post('${ApiConstants.rides}/$rideId/cancel');
      return Ride.fromJson(r.data['data'] as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  Future<Ride> endRide(String rideId, String dockId) async {
    try {
      final r = await _dio.post(
        '${ApiConstants.rides}/$rideId/end',
        data: {'dock_id': dockId},
      );
      return Ride.fromJson(r.data['data'] as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  /// Server-calculated fare estimate. Read-only on the server: it neither
  /// reserves a slot nor charges the wallet.
  Future<FareQuote> getFareQuote(
    String rideId,
    String destinationDockId,
  ) async {
    try {
      final r = await _dio.get(
        '${ApiConstants.rides}/$rideId/fare-estimate',
        queryParameters: {'destination_dock_id': destinationDockId},
      );
      return FareQuote.fromJson(r.data['data'] as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  Future<FareQuote> getPreRideFareQuote(
    String originDockId,
    String destinationDockId,
  ) async {
    try {
      final r = await _dio.get(
        '${ApiConstants.rides}/fare-quote',
        queryParameters: {
          'origin_dock_id': originDockId,
          'destination_dock_id': destinationDockId,
        },
      );
      return FareQuote.fromJson(r.data['data'] as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  Future<FareQuote> acceptFareQuote(
    String rideId,
    String destinationDockId,
  ) async {
    try {
      final r = await _dio.post(
        '${ApiConstants.rides}/$rideId/quote',
        data: {'destination_dock_id': destinationDockId},
      );
      return FareQuote.fromJson(r.data['data'] as Map<String, dynamic>);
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
