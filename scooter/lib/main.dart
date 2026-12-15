import 'package:firebase_core/firebase_core.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:scooter/app.dart';
import 'package:scooter/core/logging/app_logger.dart';
import 'package:scooter/firebase_options.dart';

void main() async {
  WidgetsFlutterBinding.ensureInitialized();
  AppLogger.debug('Initialising Firebase');

  await Firebase.initializeApp(options: DefaultFirebaseOptions.currentPlatform);
  AppLogger.debug('Firebase initialised');
  runApp(const ProviderScope(child: ScooterApp()));
}