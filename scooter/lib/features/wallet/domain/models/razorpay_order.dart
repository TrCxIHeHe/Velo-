/// Razorpay order (retained for Stage 3; the endpoint is disabled in Stage 1).
class RazorpayOrder {
  const RazorpayOrder({
    required this.orderId,
    required this.amountPaise,
    required this.currency,
    required this.keyId,
  });

  final String orderId;
  final int amountPaise;
  final String currency;
  final String keyId;

  factory RazorpayOrder.fromJson(Map<String, dynamic> json) => RazorpayOrder(
        orderId: json['order_id'] as String,
        amountPaise: (json['amount_paise'] as num).toInt(),
        currency: json['currency'] as String,
        keyId: json['key_id'] as String,
      );
}
