// S-H12: the app must never print, and never log credentials.
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:scooter/core/logging/app_logger.dart';

Iterable<File> _dartSources() => Directory('lib')
    .listSync(recursive: true)
    .whereType<File>()
    .where((f) => f.path.endsWith('.dart'));

void main() {
  test('lib/ contains no print() calls', () {
    final offenders = <String>[];
    final bare = RegExp(r'(^|[^A-Za-z_.])print\(');
    for (final file in _dartSources()) {
      final lines = file.readAsLinesSync();
      for (var i = 0; i < lines.length; i++) {
        final line = lines[i].trimLeft();
        if (line.startsWith('//')) continue;
        if (bare.hasMatch(line)) offenders.add('${file.path}:${i + 1}');
      }
    }
    expect(offenders, isEmpty, reason: 'use AppLogger instead of print');
  });

  test('no log call interpolates a token variable', () {
    final logCall = RegExp(r'(debugPrint|AppLogger\.\w+)\(([^;]*)');
    final secretVar = RegExp(
      r'\$\{?[A-Za-z_.]*(token|Token|password|secret|Secret)\b',
    );
    final offenders = <String>[];
    for (final file in _dartSources()) {
      final lines = file.readAsLinesSync();
      for (var i = 0; i < lines.length; i++) {
        final call = logCall.firstMatch(lines[i]);
        if (call != null && secretVar.hasMatch(call.group(2)!)) {
          offenders.add('${file.path}:${i + 1}');
        }
      }
    }
    expect(offenders, isEmpty);
  });

  group('AppLogger.redact', () {
    test('bearer tokens and JWTs', () {
      const jwt = 'eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl';
      final out = AppLogger.redact('Authorization: Bearer $jwt and $jwt');
      expect(out, isNot(contains(jwt)));
      expect(out, contains('[REDACTED]'));
    });

    test('token key/value pairs and ride QR tokens', () {
      final out = AppLogger.redact(
        '{"access_token": "abc123", "refresh_token":"def456"} qr=rt2_SECRETvalue',
      );
      expect(out, isNot(contains('abc123')));
      expect(out, isNot(contains('def456')));
      expect(out, isNot(contains('rt2_SECRETvalue')));
    });

    test('ordinary text is untouched', () {
      expect(AppLogger.redact('Ride started at dock A'), 'Ride started at dock A');
    });
  });
}
