import 'package:intl/intl.dart';

/// Formats a server-provided amount in the server-provided currency.
/// The client never computes or converts money, it only presents it.
String formatMoney(num amount, String currencyCode) {
  final code = currencyCode.toUpperCase();
  final format = code == 'INR'
      ? NumberFormat.currency(locale: 'en_IN', symbol: '₹', decimalDigits: 2)
      : NumberFormat.currency(locale: 'en_IN', name: code, decimalDigits: 2);
  return format.format(amount);
}

final NumberFormat _grouping = NumberFormat.decimalPattern('en_IN');

/// Formats integer paise exactly (no floating point): 123456 -> "₹1,234.56".
String formatPaise(int paise, [String currencyCode = 'INR']) {
  final negative = paise < 0;
  final absolute = paise.abs();
  final rupees = _grouping.format(absolute ~/ 100);
  final fraction = (absolute % 100).toString().padLeft(2, '0');
  final code = currencyCode.toUpperCase();
  final symbol = code == 'INR' ? '₹' : '$code ';
  return '${negative ? '-' : ''}$symbol$rupees.$fraction';
}

final RegExp _amountPattern = RegExp(r'^(\d{1,9})(?:\.(\d{1,2}))?$');

/// Parses user-entered rupees ("150", "150.5", "150.50") into paise without
/// ever going through a double. Returns null for anything else (more than two
/// decimals, signs, separators, empty input).
int? parseRupeesToPaise(String input) {
  final match = _amountPattern.firstMatch(input.trim());
  if (match == null) return null;
  final rupees = int.parse(match.group(1)!);
  final fraction = (match.group(2) ?? '').padRight(2, '0');
  return rupees * 100 + int.parse(fraction);
}

/// Legacy fallback only: a server that predates the *_paise fields sent
/// rupees as a JSON number with at most two decimals.
int paiseFromLegacyRupees(num rupees) => (rupees * 100).round();
