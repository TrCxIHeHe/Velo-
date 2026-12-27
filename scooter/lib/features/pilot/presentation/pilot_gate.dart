import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:scooter/features/pilot/presentation/pilot_enroll_screen.dart';
import 'package:scooter/features/pilot/presentation/pilot_providers.dart';

/// Asks the pilot signup questions once, before the home screen. If the status
/// cannot be loaded the app opens normally: analytics never blocks a ride.
class PilotGate extends ConsumerWidget {
  const PilotGate({super.key, required this.child});

  final Widget child;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final status = ref.watch(pilotStatusProvider);
    final value = status.valueOrNull;
    if (value == null && status.isLoading) {
      return const Scaffold(body: Center(child: CircularProgressIndicator()));
    }
    if (value != null && value.needsAnswer) {
      return const PilotEnrollScreen();
    }
    return child;
  }
}
