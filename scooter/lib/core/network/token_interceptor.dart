import 'dart:async';

import 'package:dio/dio.dart';
import 'package:scooter/core/constants/api_constants.dart';
import 'package:scooter/core/logging/app_logger.dart';
import 'package:scooter/core/storage/secure_storage.dart';

/// Attaches the access token and device id, and refreshes on 401.
///
/// Refresh is SINGLE-FLIGHT: every 401 (other than from the refresh call
/// itself) awaits the same in-flight refresh. The backend rotates a refresh
/// token at most once, so parallel refreshes would only fail; one shared
/// refresh keeps the session. On success each failed request is retried
/// exactly once (`extra['retried']`); on failure the session is cleared and
/// [onSessionExpired] runs once for that refresh.
class TokenInterceptor extends Interceptor {
  TokenInterceptor({
    required this.storage,
    required this.dio,
    required this.onSessionExpired,
  });

  static const String retriedKey = 'retried';

  final SecureStorageService storage;
  final Dio dio;
  final void Function() onSessionExpired;
  Completer<bool>? _refreshInFlight;

  bool _isRefreshCall(RequestOptions options) =>
      options.path.contains(ApiConstants.refresh);

  @override
  Future<void> onRequest(
    RequestOptions options,
    RequestInterceptorHandler handler,
  ) async {
    // The refresh call never carries the (stale) access token.
    if (_isRefreshCall(options)) {
      options.headers.remove('Authorization');
    } else {
      final token = await storage.getAccessToken();
      if (token != null) {
        options.headers['Authorization'] = 'Bearer $token';
      }
    }
    // Binds refresh tokens to this install (backend AuthService.refresh).
    options.headers['X-Device-Id'] = await storage.getOrCreateDeviceId();
    handler.next(options);
  }

  @override
  Future<void> onError(
    DioException err,
    ErrorInterceptorHandler handler,
  ) async {
    final options = err.requestOptions;
    final is401 = err.response?.statusCode == 401;
    if (!is401 || _isRefreshCall(options) || options.extra[retriedKey] == true) {
      handler.next(err);
      return;
    }

    final sentToken = options.headers['Authorization'];
    final current = await storage.getAccessToken();
    // A request sent with an older token while another refresh already
    // finished: just retry with the current token, no new refresh.
    final alreadyRefreshed =
        current != null && sentToken != null && sentToken != 'Bearer $current';
    final ok = alreadyRefreshed || await _refreshOnce();
    if (!ok) {
      handler.next(err);
      return;
    }

    try {
      final token = await storage.getAccessToken();
      options.headers['Authorization'] = 'Bearer $token';
      options.extra[retriedKey] = true;
      handler.resolve(await dio.fetch(options));
    } on DioException catch (retryError) {
      handler.next(retryError);
    }
  }

  /// Starts a refresh, or joins the one already running.
  Future<bool> _refreshOnce() {
    final inFlight = _refreshInFlight;
    if (inFlight != null) return inFlight.future;

    final completer = Completer<bool>();
    _refreshInFlight = completer;
    () async {
      var ok = false;
      try {
        ok = await _attemptRefresh();
        if (!ok) {
          await storage.clearSession();
          onSessionExpired();
        }
      } catch (error) {
        AppLogger.error('Token refresh failed', error);
      } finally {
        _refreshInFlight = null;
        completer.complete(ok);
      }
    }();
    return completer.future;
  }

  Future<bool> _attemptRefresh() async {
    final refreshToken = await storage.getRefreshToken();
    if (refreshToken == null) return false;
    try {
      final response = await dio.post(
        ApiConstants.refresh,
        data: {'refresh_token': refreshToken},
      );
      final data = response.data['data'] as Map<String, dynamic>;
      await storage.saveSession(
        accessToken: data['access_token'] as String,
        refreshToken: data['refresh_token'] as String,
      );
      return true;
    } on DioException catch (error) {
      AppLogger.debug('Refresh rejected (status ${error.response?.statusCode})');
      return false;
    }
  }
}
