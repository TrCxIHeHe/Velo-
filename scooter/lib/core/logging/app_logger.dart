import 'package:flutter/foundation.dart';

/// The app's only logger.
///
/// * Logs only in debug builds (`kDebugMode`); release builds log nothing.
/// * Every message is redacted first: bearer tokens, JWTs, ride QR tokens and
///   any `*token*` key/value pair are replaced with `[REDACTED]`.
/// * `print` is forbidden by `analysis_options.yaml` (`avoid_print`), and
///   `test/security/no_sensitive_logging_test.dart` scans `lib/` for it.
class AppLogger {
  AppLogger._();

  static final List<RegExp> _secrets = <RegExp>[
    RegExp(r'Bearer\s+[A-Za-z0-9\-._~+/]+=*', caseSensitive: false),
    RegExp(r'eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]*'),
    RegExp(r'rt2_[A-Za-z0-9_\-]+'),
    RegExp(
      r'''(["']?[A-Za-z_]*token[A-Za-z_]*["']?\s*[:=]\s*)["']?[^"',\s}]+''',
      caseSensitive: false,
    ),
  ];

  /// Returns [message] with every recognised secret replaced.
  static String redact(String message) {
    var out = message;
    for (final pattern in _secrets) {
      out = out.replaceAllMapped(pattern, (m) {
        final keep = m.groupCount >= 1 ? (m.group(1) ?? '') : '';
        return '$keep[REDACTED]';
      });
    }
    return out;
  }

  static void debug(String message) {
    if (kDebugMode) debugPrint('[velo] ${redact(message)}');
  }

  static void error(String message, [Object? error]) {
    if (!kDebugMode) return;
    final detail = error == null ? '' : ': ${redact(error.toString())}';
    debugPrint('[velo][error] ${redact(message)}$detail');
  }
}
