import 'package:flutter/material.dart';
import 'package:im_l10n/im_l10n.dart';
import 'package:im_shared_features/e2ee.dart';

Future<bool> showE2eeBackupDialog(
  BuildContext context,
  E2eeManager manager,
) async {
  return await showDialog<bool>(
        context: context,
        barrierDismissible: false,
        builder: (_) => _RecoveryPassphraseDialog(
          manager: manager,
          restore: false,
        ),
      ) ??
      false;
}

Future<bool> showE2eeRestoreDialog(
  BuildContext context,
  E2eeManager manager,
) async {
  return await showDialog<bool>(
        context: context,
        barrierDismissible: false,
        builder: (_) => _RecoveryPassphraseDialog(
          manager: manager,
          restore: true,
        ),
      ) ??
      false;
}

Future<void> showE2eeDevicesDialog(
  BuildContext context,
  E2eeManager manager,
) {
  return showDialog<void>(
    context: context,
    builder: (_) => _E2eeDevicesDialog(manager: manager),
  );
}

class _RecoveryPassphraseDialog extends StatefulWidget {
  const _RecoveryPassphraseDialog({
    required this.manager,
    required this.restore,
  });

  final E2eeManager manager;
  final bool restore;

  @override
  State<_RecoveryPassphraseDialog> createState() =>
      _RecoveryPassphraseDialogState();
}

class _RecoveryPassphraseDialogState
    extends State<_RecoveryPassphraseDialog> {
  final _passphrase = TextEditingController();
  final _confirmation = TextEditingController();
  bool _busy = false;
  bool _obscure = true;
  String? _error;

  @override
  void dispose() {
    _passphrase.clear();
    _confirmation.clear();
    _passphrase.dispose();
    _confirmation.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final loc = AppLocalizations.of(context)!;
    return AlertDialog(
      title: Text(
        widget.restore ? loc.securityE2eeRestore : loc.securityE2eeBackup,
      ),
      content: SizedBox(
        width: 440,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              widget.restore
                  ? loc.securityE2eeRestoreWarning
                  : loc.securityE2eeBackupWarning,
            ),
            const SizedBox(height: 16),
            Semantics(
              identifier: 'im.settings.e2ee.passphrase',
              textField: true,
              child: TextField(
                controller: _passphrase,
                obscureText: _obscure,
                enabled: !_busy,
                autofillHints: const [AutofillHints.newPassword],
                decoration: InputDecoration(
                  labelText: loc.securityE2eePassphrase,
                  suffixIcon: IconButton(
                    onPressed: _busy
                        ? null
                        : () => setState(() => _obscure = !_obscure),
                    icon: Icon(
                      _obscure ? Icons.visibility : Icons.visibility_off,
                    ),
                  ),
                ),
              ),
            ),
            if (!widget.restore) ...[
              const SizedBox(height: 12),
              Semantics(
                identifier: 'im.settings.e2ee.passphrase.confirm',
                textField: true,
                child: TextField(
                  controller: _confirmation,
                  obscureText: _obscure,
                  enabled: !_busy,
                  autofillHints: const [AutofillHints.newPassword],
                  decoration: InputDecoration(
                    labelText: loc.securityE2eePassphraseConfirm,
                  ),
                ),
              ),
            ],
            if (_error != null) ...[
              const SizedBox(height: 12),
              Text(
                _error!,
                style: TextStyle(color: Theme.of(context).colorScheme.error),
              ),
            ],
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: _busy ? null : () => Navigator.of(context).pop(false),
          child: Text(loc.commonCancel),
        ),
        Semantics(
          identifier: widget.restore
              ? 'im.settings.e2ee.restore.confirm'
              : 'im.settings.e2ee.backup.confirm',
          button: true,
          child: FilledButton(
            onPressed: _busy ? null : _submit,
            child: _busy
                ? const SizedBox.square(
                    dimension: 18,
                    child: CircularProgressIndicator(strokeWidth: 2),
                  )
                : Text(loc.commonConfirm),
          ),
        ),
      ],
    );
  }

  Future<void> _submit() async {
    final loc = AppLocalizations.of(context)!;
    final passphrase = _passphrase.text;
    if (passphrase.runes.length < E2eeBackupCipher.minPassphraseRunes ||
        (!widget.restore && passphrase != _confirmation.text)) {
      setState(() => _error = loc.securityE2eePassphraseMismatch);
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      if (widget.restore) {
        await widget.manager.restoreKeyBackup(passphrase);
      } else {
        await widget.manager.createKeyBackup(passphrase);
      }
      _passphrase.clear();
      _confirmation.clear();
      if (mounted) Navigator.of(context).pop(true);
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _error = loc.securityE2eeOperationFailed;
      });
    }
  }
}

class _E2eeDevicesDialog extends StatefulWidget {
  const _E2eeDevicesDialog({required this.manager});

  final E2eeManager manager;

  @override
  State<_E2eeDevicesDialog> createState() => _E2eeDevicesDialogState();
}

class _E2eeDevicesDialogState extends State<_E2eeDevicesDialog> {
  late Future<_DeviceSnapshot> _snapshot;

  @override
  void initState() {
    super.initState();
    _reload();
  }

  void _reload() {
    _snapshot = _loadSnapshot();
  }

  Future<_DeviceSnapshot> _loadSnapshot() async {
    final currentDeviceId = await widget.manager.getCurrentDeviceId();
    final devices = await widget.manager.listOwnDevices();
    return _DeviceSnapshot(currentDeviceId, devices);
  }

  @override
  Widget build(BuildContext context) {
    final loc = AppLocalizations.of(context)!;
    return AlertDialog(
      title: Text(loc.securityE2eeDevices),
      content: SizedBox(
        width: 520,
        child: FutureBuilder<_DeviceSnapshot>(
          future: _snapshot,
          builder: (context, snapshot) {
            if (snapshot.connectionState != ConnectionState.done) {
              return const SizedBox(
                height: 120,
                child: Center(child: CircularProgressIndicator()),
              );
            }
            if (snapshot.hasError) {
              return Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Text(loc.securityE2eeOperationFailed),
                  const SizedBox(height: 8),
                  TextButton(
                    onPressed: () => setState(_reload),
                    child: Text(loc.commonConfirm),
                  ),
                ],
              );
            }
            final data = snapshot.requireData;
            if (data.devices.isEmpty) {
              return Padding(
                padding: const EdgeInsets.all(24),
                child: Text(loc.securityE2eeNoDevices),
              );
            }
            return ConstrainedBox(
              constraints: const BoxConstraints(maxHeight: 420),
              child: ListView.separated(
                shrinkWrap: true,
                itemCount: data.devices.length,
                separatorBuilder: (_, __) => const Divider(height: 1),
                itemBuilder: (context, index) {
                  final device = data.devices[index];
                  final deviceId = device['deviceId']?.toString() ?? '';
                  final isCurrent = deviceId == data.currentDeviceId;
                  return Semantics(
                    identifier: 'im.settings.e2ee.device.$index',
                    child: ListTile(
                      leading: const Icon(Icons.devices_other),
                      title: Text(_maskedDeviceId(deviceId)),
                      subtitle: Text(device['lastActiveAt']?.toString() ?? ''),
                      trailing: isCurrent
                          ? Chip(label: Text(loc.securityE2eeCurrentDevice))
                          : TextButton(
                              onPressed: () => _confirmRevoke(deviceId),
                              child: Text(loc.securityE2eeRevoke),
                            ),
                    ),
                  );
                },
              ),
            );
          },
        ),
      ),
      actions: [
        Semantics(
          identifier: 'im.settings.e2ee.devices.close',
          button: true,
          child: TextButton(
            onPressed: () => Navigator.of(context).pop(),
            child: Text(loc.commonClose),
          ),
        ),
      ],
    );
  }

  Future<void> _confirmRevoke(String deviceId) async {
    final loc = AppLocalizations.of(context)!;
    final confirmed = await showDialog<bool>(
          context: context,
          builder: (dialogContext) => AlertDialog(
            title: Text(loc.securityE2eeRevokeTitle),
            content: Text(loc.securityE2eeRevokeMessage),
            actions: [
              TextButton(
                onPressed: () => Navigator.of(dialogContext).pop(false),
                child: Text(loc.commonCancel),
              ),
              FilledButton(
                onPressed: () => Navigator.of(dialogContext).pop(true),
                child: Text(loc.securityE2eeRevoke),
              ),
            ],
          ),
        ) ??
        false;
    if (!confirmed || !mounted) return;
    try {
      await widget.manager.revokeDevice(deviceId);
      if (!mounted) return;
      setState(_reload);
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(loc.securityE2eeRevokeSuccess)),
      );
    } catch (_) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(loc.securityE2eeOperationFailed)),
      );
    }
  }

  static String _maskedDeviceId(String deviceId) {
    if (deviceId.length <= 14) return deviceId;
    return '${deviceId.substring(0, 8)}…${deviceId.substring(deviceId.length - 4)}';
  }
}

class _DeviceSnapshot {
  const _DeviceSnapshot(this.currentDeviceId, this.devices);

  final String currentDeviceId;
  final List<Map<String, dynamic>> devices;
}
