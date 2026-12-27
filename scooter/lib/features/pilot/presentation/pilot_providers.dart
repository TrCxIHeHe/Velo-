import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:scooter/features/auth/presentation/providers/auth_providers.dart';
import 'package:scooter/features/pilot/data/pilot_remote_datasource.dart';

final Provider<PilotRemoteDataSource> pilotDataSourceProvider =
    Provider<PilotRemoteDataSource>(
  (ref) => PilotRemoteDataSource(ref.watch(dioProvider)),
);

/// Refetched when a different account signs in.
final pilotStatusProvider = FutureProvider.autoDispose<PilotStatus>((ref) {
  ref.watch(currentUserProvider.select((user) => user?.id));
  return ref.watch(pilotDataSourceProvider).status();
});
