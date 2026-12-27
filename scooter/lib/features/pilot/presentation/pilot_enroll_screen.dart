import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:scooter/core/errors/app_exception.dart';
import 'package:scooter/core/widgets/app_button.dart';
import 'package:scooter/core/widgets/app_snackbar.dart';
import 'package:scooter/core/widgets/app_text_field.dart';
import 'package:scooter/features/pilot/presentation/pilot_providers.dart';

/// Values must match the backend's CAMPUSES and SOURCES.
const Map<String, String> pilotCampuses = {
  'BMSCE': 'BMSCE',
  'OTHER': 'Somewhere else',
};

const Map<String, String> pilotSources = {
  'PEER_REFERRAL': 'A classmate gave me their code',
  'DOCK_OBSERVED': 'I saw someone using the dock',
  'WHATSAPP_GROUP': 'A WhatsApp group',
  'CAMPUS_EVENT': 'A campus event',
  'PAID_AD': 'An advertisement',
  'OTHER': 'Something else',
};

class PilotEnrollScreen extends ConsumerStatefulWidget {
  const PilotEnrollScreen({super.key});

  @override
  ConsumerState<PilotEnrollScreen> createState() => _PilotEnrollScreenState();
}

class _PilotEnrollScreenState extends ConsumerState<PilotEnrollScreen> {
  final _code = TextEditingController();
  String? _campus;
  String? _source;
  bool _saving = false;

  @override
  void dispose() {
    _code.dispose();
    super.dispose();
  }

  bool get _complete =>
      _campus != null &&
      _source != null &&
      (_source != 'PEER_REFERRAL' || _code.text.trim().isNotEmpty);

  Future<void> _submit() async {
    setState(() => _saving = true);
    try {
      await ref.read(pilotDataSourceProvider).enroll(
            campus: _campus!,
            source: _source!,
            referralCode:
                _source == 'PEER_REFERRAL' ? _code.text.trim() : null,
          );
      if (!mounted) return;
      ref.invalidate(pilotStatusProvider);
    } on AppException catch (e) {
      if (!mounted) return;
      if (e is ApiException && e.code == 'PILOT_ALREADY_ENROLLED') {
        ref.invalidate(pilotStatusProvider);
        return;
      }
      setState(() => _saving = false);
      showAppSnackbar(context, e.message, isError: true);
    }
  }

  Widget _choices(
    Map<String, String> options,
    String? selected,
    ValueChanged<String> onPick,
  ) {
    return Wrap(
      spacing: 8,
      runSpacing: 8,
      children: [
        for (final option in options.entries)
          ChoiceChip(
            label: Text(option.value),
            selected: selected == option.key,
            onSelected: _saving ? null : (_) => onPick(option.key),
          ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Scaffold(
      appBar: AppBar(title: const Text('Before your first ride')),
      body: ListView(
        padding: const EdgeInsets.all(24),
        children: [
          Text('Where do you study?', style: theme.textTheme.labelLarge),
          const SizedBox(height: 8),
          _choices(pilotCampuses, _campus, (v) => setState(() => _campus = v)),
          const SizedBox(height: 24),
          Text('How did you hear about Velo?',
              style: theme.textTheme.labelLarge),
          const SizedBox(height: 8),
          _choices(pilotSources, _source, (v) => setState(() => _source = v)),
          if (_source == 'PEER_REFERRAL') ...[
            const SizedBox(height: 16),
            AppTextField(
              label: "Classmate's code",
              controller: _code,
              maxLength: 6,
              onChanged: (_) => setState(() {}),
            ),
          ],
          const SizedBox(height: 32),
          PrimaryButton(
            label: 'Continue',
            loading: _saving,
            onPressed: _complete ? _submit : null,
          ),
        ],
      ),
    );
  }
}
