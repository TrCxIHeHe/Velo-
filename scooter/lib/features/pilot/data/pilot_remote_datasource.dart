import 'package:dio/dio.dart';
import 'package:scooter/core/errors/app_exception.dart';

class PilotStatus {
  const PilotStatus({
    required this.pilotActive,
    required this.enrolled,
    this.referralCode,
  });

  final bool pilotActive;
  final bool enrolled;
  final String? referralCode;

  bool get needsAnswer => pilotActive && !enrolled;

  factory PilotStatus.fromJson(Map<String, dynamic> json) => PilotStatus(
        pilotActive: json['pilot_active'] as bool,
        enrolled: json['enrolled'] as bool,
        referralCode: json['referral_code'] as String?,
      );
}

class PilotRemoteDataSource {
  const PilotRemoteDataSource(this._dio);

  static const String _path = '/pilot/me';

  final Dio _dio;

  Future<PilotStatus> status() async {
    try {
      final r = await _dio.get(_path);
      return PilotStatus.fromJson(r.data['data'] as Map<String, dynamic>);
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  Future<void> enroll({
    required String campus,
    required String source,
    String? referralCode,
  }) async {
    try {
      await _dio.post(_path, data: {
        'campus': campus,
        'source': source,
        'referral_code': referralCode,
      });
    } on DioException catch (e) {
      throw _map(e);
    }
  }

  AppException _map(DioException e) {
    final body = e.response?.data;
    if (body is Map && body['error'] is Map) {
      final error = body['error'] as Map;
      return ApiException(
        code: error['code'] as String,
        message: error['message'] as String,
      );
    }
    return const NetworkException();
  }
}
