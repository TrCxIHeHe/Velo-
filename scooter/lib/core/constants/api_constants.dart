abstract final class ApiConstants {
  static const String baseUrl = String.fromEnvironment(
    'API_BASE_URL',
    defaultValue: 'http://127.0.0.1:8000/api/v1',
  );

  static const String login = '/auth/login';
  static const String refresh = '/auth/refresh';
  static const String logout = '/auth/logout';
  static const String me = '/auth/me';

  static const String wallet = '/wallet';
  static const String walletTransactions = '/wallet/transactions';
  static const String paymentsOrders = '/payments/orders';
  static const String simulatedOrders = '/payments/simulated/orders';

  static const String rides = '/rides';
  static const String docks = '/docks';

  static const Duration connectTimeout = Duration(seconds: 10);
  static const Duration receiveTimeout = Duration(seconds: 10);
}