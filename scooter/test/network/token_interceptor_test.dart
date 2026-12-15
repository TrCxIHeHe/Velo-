// S-H10 (client): single-flight refresh in TokenInterceptor.
import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:scooter/core/constants/api_constants.dart';
import 'package:scooter/core/network/token_interceptor.dart';
import 'package:scooter/core/storage/secure_storage.dart';

class _MemoryStorage implements SecureStorageService {
  String? access = 'old-access';
  String? refresh = 'old-refresh';
  int clears = 0;

  @override
  Future<void> saveSession({required String accessToken, required String refreshToken}) async {
    access = accessToken;
    refresh = refreshToken;
  }

  @override
  Future<String?> getAccessToken() async => access;

  @override
  Future<String?> getRefreshToken() async => refresh;

  @override
  Future<void> clearSession() async {
    clears++;
    access = null;
    refresh = null;
  }

  @override
  Future<String> getOrCreateDeviceId() async => 'device-1';

  @override
  Future<void> saveThemeMode(String mode) async {}

  @override
  Future<String?> getThemeMode() async => null;
}

/// Protected paths accept only 'Bearer new-access'; the refresh endpoint
/// answers after a short delay so concurrent 401s overlap with it.
class _FakeAdapter implements HttpClientAdapter {
  _FakeAdapter({required this.refreshSucceeds});

  final bool refreshSucceeds;
  int refreshCalls = 0;
  final List<String?> refreshAuthHeaders = [];
  final Map<String, int> retries = {};

  ResponseBody _json(int status, Object body) => ResponseBody.fromString(
        jsonEncode(body),
        status,
        headers: {
          Headers.contentTypeHeader: [Headers.jsonContentType],
        },
      );

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    if (options.path.contains(ApiConstants.refresh)) {
      refreshCalls++;
      refreshAuthHeaders.add(options.headers['Authorization'] as String?);
      await Future<void>.delayed(const Duration(milliseconds: 50));
      return refreshSucceeds
          ? _json(200, {
              'success': true,
              'data': {'access_token': 'new-access', 'refresh_token': 'new-refresh'},
            })
          : _json(401, {
              'success': false,
              'error': {'code': 'AUTH_REFRESH_REUSE', 'message': 'x'},
            });
    }
    if (options.headers['Authorization'] == 'Bearer new-access') {
      retries[options.path] = (retries[options.path] ?? 0) + 1;
      return _json(200, {'success': true, 'data': options.path});
    }
    return _json(401, {
      'success': false,
      'error': {'code': 'AUTH_INVALID_TOKEN', 'message': 'x'},
    });
  }

  @override
  void close({bool force = false}) {}
}

({Dio dio, _MemoryStorage storage, _FakeAdapter adapter, List<int> expiries}) _setUp({
  required bool refreshSucceeds,
}) {
  final dio = Dio(BaseOptions(baseUrl: 'https://api.test'));
  final storage = _MemoryStorage();
  final adapter = _FakeAdapter(refreshSucceeds: refreshSucceeds);
  final expiries = <int>[];
  dio.httpClientAdapter = adapter;
  dio.interceptors.add(TokenInterceptor(
    storage: storage,
    dio: dio,
    onSessionExpired: () => expiries.add(1),
  ));
  return (dio: dio, storage: storage, adapter: adapter, expiries: expiries);
}

void main() {
  test('three concurrent 401s share ONE refresh, then each retries once', () async {
    final t = _setUp(refreshSucceeds: true);
    final results = await Future.wait([
      t.dio.get('/a'),
      t.dio.get('/b'),
      t.dio.get('/c'),
    ]);
    expect(results.map((r) => r.statusCode), everyElement(200));
    expect(t.adapter.refreshCalls, 1);
    expect(t.adapter.retries, {'/a': 1, '/b': 1, '/c': 1});
    expect(t.storage.access, 'new-access');
    expect(t.expiries, isEmpty);
  });

  test('the refresh call carries no stale Authorization header', () async {
    final t = _setUp(refreshSucceeds: true);
    await t.dio.get('/a');
    expect(t.adapter.refreshAuthHeaders, [null]);
  });

  test('a failed refresh expires the session exactly once', () async {
    final t = _setUp(refreshSucceeds: false);
    final outcomes = await Future.wait([
      t.dio.get('/a').then((_) => 'ok', onError: (_) => 'failed'),
      t.dio.get('/b').then((_) => 'ok', onError: (_) => 'failed'),
      t.dio.get('/c').then((_) => 'ok', onError: (_) => 'failed'),
    ]);
    expect(outcomes, everyElement('failed'));
    expect(t.adapter.refreshCalls, 1);
    expect(t.expiries.length, 1);
    expect(t.storage.clears, 1);
  });

  test('a retried request that still gets 401 is not retried again', () async {
    final t = _setUp(refreshSucceeds: true);
    t.storage.access = 'old-access';
    final options = Options(extra: {TokenInterceptor.retriedKey: true});
    await expectLater(t.dio.get('/a', options: options), throwsA(isA<DioException>()));
    expect(t.adapter.refreshCalls, 0);
  });
}
