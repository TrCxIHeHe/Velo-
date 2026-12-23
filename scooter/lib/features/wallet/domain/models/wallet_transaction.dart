import 'package:scooter/core/utils/money.dart';

enum WalletTransactionType {
  credit,
  debit;

  static WalletTransactionType fromJson(String value) => switch (value) {
        'CREDIT' => WalletTransactionType.credit,
        'DEBIT' => WalletTransactionType.debit,
        _ => WalletTransactionType.debit,
      };
}

enum WalletTransactionSource {
  topup,
  simulatedTopup,
  rideFare,
  refund,
  adminAdjustment,
  legacyOpeningBalance,
  legacyTopup,
  unknown;

  static WalletTransactionSource fromJson(String value) => switch (value) {
        'TOPUP' => WalletTransactionSource.topup,
        'SIMULATED_TOPUP' => WalletTransactionSource.simulatedTopup,
        'RIDE_FARE' => WalletTransactionSource.rideFare,
        'REFUND' => WalletTransactionSource.refund,
        'ADMIN_ADJUSTMENT' => WalletTransactionSource.adminAdjustment,
        'LEGACY_OPENING_BALANCE' => WalletTransactionSource.legacyOpeningBalance,
        'LEGACY_TOPUP' => WalletTransactionSource.legacyTopup,
        _ => WalletTransactionSource.unknown,
      };
}

/// Which isolated fund a transaction moved.
enum FundType {
  real,
  simulated;

  /// Missing on an older server: all pre-Stage-1 money is demo credit.
  static FundType fromJson(String? value) =>
      value == 'REAL' ? FundType.real : FundType.simulated;
}

class WalletTransaction {
  const WalletTransaction({
    required this.id,
    required this.type,
    required this.source,
    required this.fundType,
    required this.amountPaise,
    required this.balanceAfterPaise,
    required this.createdAt,
    this.fundBalanceAfterPaise,
    this.referenceId,
    this.note,
  });

  final String id;
  final WalletTransactionType type;
  final WalletTransactionSource source;
  final FundType fundType;
  final int amountPaise;

  /// The wallet AGGREGATE after this transaction.
  final int balanceAfterPaise;
  final int? fundBalanceAfterPaise;
  final String? referenceId;
  final String? note;
  final DateTime createdAt;

  bool get isDemo => fundType == FundType.simulated;
  double get amount => amountPaise / 100;
  double get balanceAfter => balanceAfterPaise / 100;

  factory WalletTransaction.fromJson(Map<String, dynamic> json) => WalletTransaction(
        id: json['id'] as String,
        type: WalletTransactionType.fromJson(json['type'] as String),
        source: WalletTransactionSource.fromJson(json['source'] as String),
        fundType: FundType.fromJson(json['fund_type'] as String?),
        amountPaise: (json['amount_paise'] as num?)?.toInt() ??
            paiseFromLegacyRupees(json['amount'] as num),
        balanceAfterPaise: (json['balance_after_paise'] as num?)?.toInt() ??
            paiseFromLegacyRupees(json['balance_after'] as num),
        fundBalanceAfterPaise: (json['fund_balance_after_paise'] as num?)?.toInt(),
        referenceId: json['reference_id'] as String?,
        note: json['note'] as String?,
        createdAt: DateTime.parse(json['created_at'] as String),
      );
}

class TransactionPage {
  const TransactionPage({required this.items, required this.total});

  final List<WalletTransaction> items;
  final int total;

  factory TransactionPage.fromJson(Map<String, dynamic> json) => TransactionPage(
        items: (json['items'] as List)
            .map((e) => WalletTransaction.fromJson(e as Map<String, dynamic>))
            .toList(),
        total: json['total'] as int,
      );
}
