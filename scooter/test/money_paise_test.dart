import 'package:flutter_test/flutter_test.dart';
import 'package:scooter/core/utils/money.dart';

void main() {
  group('formatPaise (exact, no doubles)', () {
    test('formats rupees and paise', () {
      expect(formatPaise(0), '₹0.00');
      expect(formatPaise(5), '₹0.05');
      expect(formatPaise(15050), '₹150.50');
      expect(formatPaise(12345678), '₹1,23,456.78');
      expect(formatPaise(-2000), '-₹20.00');
    });
  });

  group('parseRupeesToPaise', () {
    test('accepts up to two decimals', () {
      expect(parseRupeesToPaise('150'), 15000);
      expect(parseRupeesToPaise('150.5'), 15050);
      expect(parseRupeesToPaise(' 150.50 '), 15050);
      expect(parseRupeesToPaise('0.01'), 1);
    });

    test('rejects anything else instead of rounding', () {
      for (final bad in ['', '1.005', '-5', '1,000', 'abc', '.5', '1e3', '1.']) {
        expect(parseRupeesToPaise(bad), isNull, reason: bad);
      }
    });

    test('0.1 + 0.2 style input is exact', () {
      expect(parseRupeesToPaise('0.30'), 30);
    });
  });
}
