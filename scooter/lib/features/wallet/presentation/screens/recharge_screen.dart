import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:scooter/core/utils/money.dart';
import 'package:scooter/core/widgets/app_button.dart';
import 'package:scooter/core/widgets/app_text_field.dart';
import 'package:scooter/core/widgets/demo_badge.dart';
import 'package:scooter/features/wallet/presentation/providers/simulated_topup_notifier.dart';

/// Quick amounts in paise (₹100, ₹200, ₹500, ₹1,000).
const List<int> _quickAmountsPaise = [10000, 20000, 50000, 100000];

/// Stage 1 top-up: SIMULATED demo credit only (no payment provider).
class RechargeScreen extends ConsumerStatefulWidget {
  const RechargeScreen({super.key});

  @override
  ConsumerState<RechargeScreen> createState() => _RechargeScreenState();
}

class _RechargeScreenState extends ConsumerState<RechargeScreen> {
  final _amountCtrl = TextEditingController();
  int? _selectedQuickPaise;
  String? _inputError;

  @override
  void dispose() {
    _amountCtrl.dispose();
    super.dispose();
  }

  void _selectQuickAmount(int paise) {
    setState(() {
      _selectedQuickPaise = paise;
      _amountCtrl.text = (paise ~/ 100).toString();
      _inputError = null;
    });
  }

  Future<void> _submit() async {
    final paise = parseRupeesToPaise(_amountCtrl.text);
    if (paise == null || paise <= 0) {
      setState(() => _inputError = 'Enter an amount like 150 or 150.50.');
      return;
    }
    setState(() => _inputError = null);
    await ref.read(simulatedTopUpProvider.notifier).submit(paise);
  }

  @override
  Widget build(BuildContext context) {
    final state = ref.watch(simulatedTopUpProvider);
    if (state is TopUpCredited) {
      return _CreditedView(amountPaise: state.order.amountPaise);
    }

    final busy = state is TopUpCreating || state is TopUpConfirming;
    final failure = state is TopUpFailed ? state : null;

    return Scaffold(
      appBar: AppBar(title: const Text('Add Demo Credit')),
      body: SafeArea(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const DemoCreditBanner(),
              const SizedBox(height: 20),
              Text('Choose an amount', style: Theme.of(context).textTheme.titleMedium),
              const SizedBox(height: 16),
              Wrap(
                spacing: 12,
                runSpacing: 12,
                children: _quickAmountsPaise
                    .map((p) => ChoiceChip(
                          label: Text(formatPaise(p)),
                          selected: _selectedQuickPaise == p,
                          onSelected: busy ? null : (_) => _selectQuickAmount(p),
                        ))
                    .toList(),
              ),
              const SizedBox(height: 24),
              AppTextField(
                label: 'Or enter a custom amount',
                controller: _amountCtrl,
                hintText: '₹0.00',
                keyboardType: const TextInputType.numberWithOptions(decimal: true),
                errorText: _inputError ?? failure?.message,
                onChanged: (_) => setState(() => _selectedQuickPaise = null),
              ),
              if (failure?.retryableOrder != null) ...[
                const SizedBox(height: 12),
                TextButton(
                  key: const Key('retry-confirm'),
                  onPressed: busy ? null : () => ref.read(simulatedTopUpProvider.notifier).retry(),
                  child: const Text('Retry confirming the same order'),
                ),
              ],
              const Spacer(),
              PrimaryButton(
                key: const Key('add-demo-credit'),
                label: state is TopUpConfirming ? 'Confirming…' : 'Add Demo Credit',
                loading: busy,
                onPressed: busy ? null : _submit,
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _CreditedView extends StatelessWidget {
  const _CreditedView({required this.amountPaise});
  final int amountPaise;

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      body: SafeArea(
        child: Center(
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(Icons.check_circle, size: 64, color: Theme.of(context).colorScheme.primary),
                const SizedBox(height: 16),
                Text('Demo credit added', style: Theme.of(context).textTheme.headlineSmall),
                const SizedBox(height: 8),
                Text(
                  '${formatPaise(amountPaise)} of simulated credit — not real money.',
                  textAlign: TextAlign.center,
                  style: Theme.of(context).textTheme.bodyLarge,
                ),
                const SizedBox(height: 32),
                PrimaryButton(label: 'Done', onPressed: () => Navigator.of(context).pop()),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
